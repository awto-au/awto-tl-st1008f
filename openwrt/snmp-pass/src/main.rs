//! st1008f-snmp-pass BASE-OID: snmpd pass_persist helper (#79). Docs: docs/SNMP-MIB-COMPARE.md
//! Serves the rows under BASE from one in-memory table, rebuilt at most every TTL s of uptime; lookups fork nothing.
//! Test overrides: ST1008F_SYSFS_ROOT, ST1008F_STATE, ST1008F_OPTICS_DIR, ST1008F_BRIDGE, ST1008F_TTL; `bridge`/`ethtool` via PATH.
mod build;

use std::fs;
use std::io::{self, BufRead, Write};
use std::os::unix::net::UnixDatagram;
use std::path::PathBuf;

pub struct Cfg {
    pub root: String,
    pub state: PathBuf,
    pub optics: PathBuf,
    pub br: String,
    pub base: String,
    ttl: i64,
}

impl Cfg {
    fn from_env() -> Cfg {
        let env = |k: &str, d: &str| std::env::var(k).ok().filter(|v| !v.is_empty()).unwrap_or_else(|| d.to_string());
        let base = std::env::args().nth(1).unwrap_or_else(|| ".1.3.6.1.2.1".into());
        let root = std::env::var("ST1008F_SYSFS_ROOT").unwrap_or_default();
        let mut br = env("ST1008F_BRIDGE", "switch"); // rc6k bridge is `switch` (vlan_filtering); br-lan = older images
        if !PathBuf::from(format!("{root}/sys/class/net/{br}/brif")).is_dir() {
            br = "br-lan".into();
        }
        Cfg {
            state: env("ST1008F_STATE", "/tmp/st1008f-snmp-pass").into(),
            optics: env("ST1008F_OPTICS_DIR", "/var/run/st1008f-optics").into(),
            ttl: env("ST1008F_TTL", "5").parse().unwrap_or(5), // poll-period cache: NMS walks take <1 s; bounds rebuilds to 0.2/s
            base: base.trim_start_matches('.').to_string(),
            root,
            br,
        }
    }
    pub fn net(&self, rel: &str) -> PathBuf {
        PathBuf::from(format!("{}/sys/class/net/{rel}", self.root))
    }
    /// One log line to syslog (/dev/log datagram, no fork); stderr when running against a test root.
    pub fn log(&self, msg: &str) {
        if self.root.is_empty() {
            let s = UnixDatagram::unbound().and_then(|s| s.send_to(format!("<13>st1008f-snmp-pass: {msg}").as_bytes(), "/dev/log"));
            if s.is_ok() {
                return;
            }
        }
        eprintln!("st1008f-snmp-pass: {msg}");
    }
}

pub struct Row {
    pub oid: Vec<u64>,
    pub ty: &'static str,
    pub val: String,
}

fn parse_oid(s: &str) -> Option<Vec<u64>> {
    s.trim_start_matches('.').split('.').map(|c| c.parse().ok()).collect()
}

fn uptime(cfg: &Cfg) -> i64 {
    let s = fs::read_to_string(format!("{}/proc/uptime", cfg.root)).unwrap_or_default();
    s.split(['.', ' ']).next().and_then(|v| v.parse().ok()).unwrap_or(0)
}

fn lookup<'a>(tbl: &'a [Row], getnext: bool, req: &[u64]) -> Option<&'a Row> {
    if getnext {
        let i = tbl.partition_point(|r| r.oid.as_slice() <= req);
        tbl.get(i)
    } else {
        let i = tbl.partition_point(|r| r.oid.as_slice() < req);
        tbl.get(i).filter(|r| r.oid == req)
    }
}

fn main() {
    let cfg = Cfg::from_env();
    let _ = fs::create_dir_all(&cfg.state);
    let base = parse_oid(&cfg.base).unwrap_or_default();
    let (mut tbl, mut last): (Vec<Row>, i64) = (Vec::new(), -1_000_000);
    let mut built = false;
    let stdin = io::stdin();
    let mut inp = stdin.lock();
    let mut out = io::BufWriter::new(io::stdout().lock());
    let mut line = String::new();
    let next = |inp: &mut io::StdinLock, line: &mut String| -> Option<String> {
        line.clear();
        (inp.read_line(line).ok()? > 0).then(|| line.trim().to_string())
    };
    while let Some(cmd) = next(&mut inp, &mut line) {
        match cmd.as_str() {
            "PING" => {
                let _ = writeln!(out, "PONG");
            }
            "get" | "getnext" => {
                let oid = next(&mut inp, &mut line).unwrap_or_default();
                let up = uptime(&cfg);
                if !built || up - last >= cfg.ttl {
                    last = up;
                    built = true;
                    tbl = build::table(&cfg, up, &base);
                }
                match parse_oid(&oid).and_then(|q| lookup(&tbl, cmd == "getnext", &q)) {
                    Some(r) => {
                        let o: Vec<String> = r.oid.iter().map(|c| c.to_string()).collect();
                        let _ = write!(out, ".{}\n{}\n{}\n", o.join("."), r.ty, r.val);
                    }
                    None => {
                        let _ = writeln!(out, "NONE");
                    }
                }
            }
            "set" => {
                let _ = next(&mut inp, &mut line);
                let _ = next(&mut inp, &mut line);
                let _ = writeln!(out, "not-writable");
            }
            _ => {
                let _ = writeln!(out, "NONE");
            }
        }
        if out.flush().is_err() {
            break;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn r(o: &str) -> Row {
        Row { oid: parse_oid(o).unwrap(), ty: "integer", val: "1".into() }
    }
    #[test]
    fn lookup_numeric_order() {
        let t = vec![r("1.2"), r("1.2.3"), r("1.10")];
        let q = |s: &str| parse_oid(s).unwrap();
        assert!(lookup(&t, false, &q("1.2.3")).is_some());
        assert!(lookup(&t, false, &q("1.3")).is_none());
        assert_eq!(lookup(&t, true, &q("1.2")).unwrap().oid, q("1.2.3"));
        assert_eq!(lookup(&t, true, &q("1.2.3")).unwrap().oid, q("1.10"));
        assert_eq!(lookup(&t, true, &q("1")).unwrap().oid, q("1.2"));
        assert!(lookup(&t, true, &q("1.10")).is_none());
    }
}
