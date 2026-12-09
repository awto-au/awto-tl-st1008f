//! Table builders: one pass over sysfs / proc / the optics snapshot; `bridge` and `ethtool -S` run once per rebuild.
use crate::{Cfg, Row};
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::fs;
use std::io::Read;
use std::path::Path;
use std::process::{Command, Stdio};
use std::sync::mpsc;
use std::time::Duration;

const STALE: i64 = 6; // 3 x st1008f-optics PERIOD (2 s)
// `bridge fdb show` = ~0.4 s CPU/wall on the SoC (ASIC dump); 3 s names a hung tool
const TOOL_S: u64 = 3;

struct T(Vec<Row>);

impl T {
    fn e(&mut self, oid: &str, ty: &'static str, val: impl Into<String>) {
        let Some(o) = crate::parse_oid(oid) else { return };
        let mut val = val.into();
        if ty == "octet" {
            val = val.to_uppercase();
        }
        self.0.push(Row { oid: o, ty, val });
    }
}

/// First line, whitespace-trimmed; None when unreadable or empty (shell `rd`).
fn rd(p: impl AsRef<Path>) -> Option<String> {
    let b = fs::read(p).ok()?;
    let s = String::from_utf8_lossy(&b);
    let l = s.split('\n').next()?.trim_matches(|c: char| c.is_ascii_whitespace() || c == '\0');
    (!l.is_empty()).then(|| l.to_string())
}

/// Shell arithmetic literal: 0x hex, leading-0 octal, decimal.
fn arith(s: &str) -> Option<i64> {
    let s = s.trim();
    if let Some(h) = s.strip_prefix("0x").or_else(|| s.strip_prefix("0X")) {
        i64::from_str_radix(h, 16).ok()
    } else if s.len() > 1 && s.starts_with('0') {
        i64::from_str_radix(&s[1..], 8).ok()
    } else {
        s.parse().ok()
    }
}

fn machex(s: &str) -> String {
    s.replace(':', " ").to_uppercase()
}

/// sysfs bridge id "8000.aabbccddeeff" -> "80 00 AA BB CC DD EE FF"
fn idoct(s: &str) -> String {
    let x: String = s.split_once('.').map(|(a, b)| format!("{a}{b}")).unwrap_or_else(|| s.to_string());
    x.as_bytes().chunks(2).map(|c| String::from_utf8_lossy(c).to_uppercase()).collect::<Vec<_>>().join(" ")
}

fn awk_num(s: &str) -> f64 {
    let s = s.trim_start();
    (0..=s.len()).rev().filter(|&i| s.is_char_boundary(i)).find_map(|i| s[..i].parse::<f64>().ok()).unwrap_or(0.0)
}

/// uW -> dBm x100 (entPhySensorPrecision 2); <= 0 uW floors at -40 dBm
fn dbm(u: &str) -> i64 {
    let u = awk_num(u);
    if u <= 0.0 {
        return -4000;
    }
    (1000.0 * (u / 1000.0).ln() / 10f64.ln() + if u >= 1000.0 { 0.5 } else { -0.5 }) as i64
}

fn run(cfg: &Cfg, cmd: &str, args: &[&str]) -> Option<String> {
    let mut c = Command::new(cmd).args(args).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::null()).spawn().ok()?;
    let mut o = c.stdout.take()?;
    let (tx, rx) = mpsc::channel();
    std::thread::spawn(move || {
        let mut b = Vec::new();
        let _ = o.read_to_end(&mut b);
        let _ = tx.send(b);
    });
    match rx.recv_timeout(Duration::from_secs(TOOL_S)) {
        Ok(b) => {
            let _ = c.wait();
            Some(String::from_utf8_lossy(&b).into_owned())
        }
        Err(_) => {
            let _ = c.kill();
            let _ = c.wait();
            cfg.log(&format!("{cmd} {}: no output end within {TOOL_S} s, rows skipped", args.join(" ")));
            None
        }
    }
}

fn want(base: &str, x: &str) -> bool {
    base.starts_with(x) || x.starts_with(base)
}

fn ifindex(cfg: &Cfg, n: &str) -> Option<u64> {
    rd(cfg.net(&format!("{n}/ifindex"))).and_then(|v| v.parse().ok())
}

/// lanN names (N numeric) in the bridge, sorted
fn brif_lans(cfg: &Cfg) -> Vec<(String, u64)> {
    let mut v: Vec<(String, u64)> = fs::read_dir(cfg.net(&format!("{}/brif", cfg.br)))
        .into_iter()
        .flatten()
        .flatten()
        .filter_map(|d| {
            let n = d.file_name().into_string().ok()?;
            let k = n.strip_prefix("lan")?.parse().ok()?;
            Some((n, k))
        })
        .collect();
    v.sort_by_key(|x| x.1);
    v
}

pub fn table(cfg: &Cfg, up: i64, base: &[u64]) -> Vec<Row> {
    let mut t = T(Vec::new());
    let b = cfg.base.as_str();
    let sens = want(b, "1.3.6.1.2.1.99");
    if sens || want(b, "1.3.6.1.2.1.47.1.1.1") {
        entity(cfg, &mut t, up, sens);
    }
    if want(b, "1.3.6.1.2.1.17") {
        bridge(cfg, &mut t);
        stp(cfg, &mut t);
        qvlan(cfg, &mut t);
    }
    if want(b, "1.3.6.1.2.1.16.1.1") {
        rmon(cfg, &mut t);
    }
    if want(b, "1.2.840.10006.300.43") {
        lag(cfg, &mut t);
    }
    let mut rows: Vec<Row> = t.0.into_iter().filter(|r| r.oid.starts_with(base)).collect();
    rows.sort_by(|a, b| a.oid.cmp(&b.oid));
    rows.dedup_by(|b, a| a.oid == b.oid);
    rows
}

/// optics snapshot: (hwmon name, attr) -> value, names in first-seen order; None = stale or missing (one log line per episode)
fn load_optics(cfg: &Cfg, up: i64) -> Option<(Vec<String>, HashMap<(String, String), String>)> {
    let text = fs::read_to_string(cfg.optics.join("snap")).ok();
    let ts = text.as_ref().and_then(|t| t.lines().next()).and_then(|l| l.split_whitespace().nth(1)).and_then(|v| v.parse::<i64>().ok());
    let flag = cfg.state.join("optics.stale");
    let Some((text, _)) = text.zip(ts).filter(|(_, ts)| up - ts <= STALE) else {
        if !flag.exists() {
            let age = ts.map(|t| format!("{} s old, ", up - t)).unwrap_or_default();
            cfg.log(&format!("optics snapshot {age}missing or older than {STALE} s: no sensor rows"));
            let _ = fs::write(&flag, "");
        }
        return None;
    };
    let _ = fs::remove_file(&flag);
    let (mut names, mut m) = (Vec::new(), HashMap::new());
    for l in text.lines() {
        let mut w = l.trim().splitn(3, char::is_whitespace);
        let (nm, at, x) = (w.next().unwrap_or(""), w.next().unwrap_or(""), w.next().unwrap_or("").trim());
        let all = format!("{nm}{at}{x}");
        if all.starts_with('#') || all.bytes().any(|c| !(c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'_' || c == b'-')) {
            continue;
        }
        if !names.iter().any(|n| n == nm) {
            names.push(nm.to_string());
        }
        m.insert((nm.to_string(), at.to_string()), x.to_string());
    }
    Some((names, m))
}

fn entity(cfg: &Cfg, t: &mut T, up: i64, want_sens: bool) {
    let b = "1.3.6.1.2.1.47.1.1.1.1";
    let ent = |t: &mut T, i: u64, descr: &str, cin: u64, class: u64, pos: u64, name: &str, ser: &str, mfg: &str, model: &str| {
        t.e(&format!("{b}.2.{i}"), "string", descr);
        t.e(&format!("{b}.4.{i}"), "integer", cin.to_string());
        t.e(&format!("{b}.5.{i}"), "integer", class.to_string());
        t.e(&format!("{b}.6.{i}"), "integer", pos.to_string());
        t.e(&format!("{b}.7.{i}"), "string", name);
        t.e(&format!("{b}.11.{i}"), "string", ser);
        t.e(&format!("{b}.12.{i}"), "string", mfg);
        t.e(&format!("{b}.13.{i}"), "string", model);
    };
    let sb = "1.3.6.1.2.1.99.1.1.1";
    let sens = |t: &mut T, i: u64, ty: u64, scale: u64, prec: u64, v: &str, units: &str| {
        t.e(&format!("{sb}.1.{i}"), "integer", ty.to_string());
        t.e(&format!("{sb}.2.{i}"), "integer", scale.to_string());
        t.e(&format!("{sb}.3.{i}"), "integer", prec.to_string());
        t.e(&format!("{sb}.4.{i}"), "integer", v);
        t.e(&format!("{sb}.5.{i}"), "integer", "1");
        t.e(&format!("{sb}.6.{i}"), "string", units);
        t.e(&format!("{sb}.7.{i}"), "timeticks", "0");
        t.e(&format!("{sb}.8.{i}"), "gauge", "1000");
    };
    let m = rd(format!("{}/proc/device-tree/model", cfg.root)).unwrap_or_else(|| "ST1008F switch".into());
    ent(t, 1, &m, 0, 3, 0, "chassis", "", "TP-Link", "TL-ST1008F");
    let Some((names, g)) = load_optics(cfg, up) else { return };
    let gv = |h: &str, a: &str| g.get(&(h.to_string(), a.to_string())).filter(|v| !v.is_empty()).cloned();
    for h in &names {
        if h == "cpu_thermal" {
            if let Some(v) = gv(h, "temp1_input") {
                ent(t, 2, "SoC temperature", 1, 8, 1, "SoC temp", "", "", "");
                if want_sens {
                    sens(t, 2, 8, 8, 0, &v, "celsius");
                }
            }
        } else if let Some(n) = h.strip_prefix("sfp_p").filter(|n| n.starts_with(|c: char| c.is_ascii_digit())).and_then(|n| n.parse::<u64>().ok()) {
            let p = 100 + n;
            let id = fs::read_to_string(cfg.optics.join(format!("ident.lan{n}"))).unwrap_or_default();
            let mut f = id.split('\n').next().unwrap_or("").splitn(3, '|');
            let (sv, sp, ss) = (f.next().unwrap_or(""), f.next().unwrap_or(""), f.next().unwrap_or(""));
            let descr = if sv.is_empty() { sp.to_string() } else { format!("{sv} {sp}") };
            ent(t, p, &descr, 1, 9, n, &format!("lan{n} SFP"), ss, sv, sp);
            let k = 1000 + n * 10;
            for (i, attr, kind) in [(1, "temp1_input", "temp"), (2, "in0_input", "vcc"), (3, "curr1_input", "bias"), (4, "power1_input", "tx"), (5, "power2_input", "rx")] {
                let Some(v) = gv(h, attr) else { continue };
                let nm = format!("lan{n} SFP {kind}");
                ent(t, k + i, &nm, p, 8, i, &nm, "", "", "");
                if !want_sens {
                    continue;
                }
                match kind {
                    "temp" => sens(t, k + i, 8, 8, 0, &v, "celsius"),
                    "vcc" => sens(t, k + i, 4, 8, 0, &v, "volts"),
                    "bias" => sens(t, k + i, 5, 8, 0, &v, "amperes"),
                    _ => sens(t, k + i, 14, 9, 2, &dbm(&v).to_string(), "dBm"),
                }
            }
        }
    }
}

struct Fdb {
    mac: String,
    port: u64,
    vlan: u64,
    perm: bool,
}

/// `bridge fdb show` rows for member ports: unicast only; `self` = ASIC copy of a learned `master` row (skipped unless permanent)
fn parse_fdb(text: &str, ports: &HashSet<String>) -> Vec<Fdb> {
    let mut seen = HashSet::new();
    let mut v = Vec::new();
    for l in text.lines() {
        let w: Vec<&str> = l.split_whitespace().collect();
        if w.len() < 3 || w[1] != "dev" || !ports.contains(w[2]) {
            continue;
        }
        let mac = w[0].to_lowercase();
        let o: Vec<&str> = mac.split(':').collect();
        if o.len() != 6 || u8::from_str_radix(o[0], 16).map(|b| b % 2 == 1).unwrap_or(true) {
            continue;
        }
        let perm = l.contains(" permanent");
        if !perm && w.iter().skip(3).any(|x| *x == "self") {
            continue;
        }
        let vlan = w.iter().position(|x| *x == "vlan").and_then(|i| w.get(i + 1)).and_then(|x| x.parse().ok()).unwrap_or(1);
        if !seen.insert((mac.clone(), vlan)) {
            continue;
        }
        let Ok(port) = w[2][3..].parse() else { continue };
        v.push(Fdb { mac, port, vlan, perm });
    }
    v
}

fn bridge(cfg: &Cfg, t: &mut T) {
    let lans = brif_lans(cfg);
    let mut np = 0;
    for (n, k) in &lans {
        let Some(idx) = ifindex(cfg, n) else { continue };
        np += 1;
        let b = "1.3.6.1.2.1.17.1.4.1";
        t.e(&format!("{b}.1.{k}"), "integer", k.to_string());
        t.e(&format!("{b}.2.{k}"), "integer", idx.to_string());
        t.e(&format!("{b}.3.{k}"), "objectid", "0.0");
        t.e(&format!("{b}.4.{k}"), "counter", "0");
        t.e(&format!("{b}.5.{k}"), "counter", "0");
    }
    if let Some(a) = rd(cfg.net(&format!("{}/address", cfg.br))) {
        t.e("1.3.6.1.2.1.17.1.1.0", "octet", machex(&a));
    }
    t.e("1.3.6.1.2.1.17.1.2.0", "integer", np.to_string());
    t.e("1.3.6.1.2.1.17.1.3.0", "integer", "2");
    let ports: HashSet<String> = lans.into_iter().map(|x| x.0).collect();
    let Some(text) = run(cfg, "bridge", &["fdb", "show", "br", &cfg.br]) else { return };
    let mut seen_mac = HashSet::new();
    for f in parse_fdb(&text, &ports) {
        let o: Vec<String> = f.mac.split(':').map(|x| u8::from_str_radix(x, 16).unwrap_or(0).to_string()).collect();
        let mo = o.join(".");
        let st = if f.perm { 4 } else { 3 };
        if seen_mac.insert(f.mac.clone()) {
            t.e(&format!("1.3.6.1.2.1.17.4.3.1.1.{mo}"), "octet", f.mac.replace(':', " "));
            t.e(&format!("1.3.6.1.2.1.17.4.3.1.2.{mo}"), "integer", f.port.to_string());
            t.e(&format!("1.3.6.1.2.1.17.4.3.1.3.{mo}"), "integer", st.to_string());
        }
        t.e(&format!("1.3.6.1.2.1.17.7.1.2.2.1.2.{}.{mo}", f.vlan), "integer", f.port.to_string());
        t.e(&format!("1.3.6.1.2.1.17.7.1.2.2.1.3.{}.{mo}", f.vlan), "integer", st.to_string());
    }
}

/// BRIDGE-MIB dot1dStp from sysfs bridge/ and brif/lanN/ (kernel STP; times in 1/100 s = USER_HZ)
fn stp(cfg: &Cfg, t: &mut T) {
    let bd = cfg.net(&format!("{}/bridge", cfg.br));
    let s = "1.3.6.1.2.1.17.2";
    let rp = rd(bd.join("root_port"));
    if let Some(v) = rd(bd.join("stp_state")) {
        t.e(&format!("{s}.1.0"), "integer", if v == "0" { "1" } else { "3" });
    }
    let simple = |t: &mut T, f: &str, cols: &[&str]| {
        if let Some(v) = rd(bd.join(f)) {
            for c in cols {
                t.e(&format!("{s}.{c}.0"), "integer", v.clone());
            }
        }
    };
    simple(t, "priority", &["2"]);
    if let Some(v) = rd(bd.join("root_id")) {
        t.e(&format!("{s}.5.0"), "octet", idoct(&v));
    }
    simple(t, "root_path_cost", &["6"]);
    simple(t, "max_age", &["8", "12"]);
    simple(t, "hello_time", &["9", "13"]);
    simple(t, "forward_delay", &["11", "14"]);
    let mut root = 0;
    for (n, k) in brif_lans(cfg) {
        let d = cfg.net(&format!("{}/brif/{n}", cfg.br));
        let p = format!("{s}.15.1");
        t.e(&format!("{p}.1.{k}"), "integer", k.to_string());
        if let Some(v) = rd(d.join("priority")) {
            t.e(&format!("{p}.2.{k}"), "integer", v);
        }
        if let Some(v) = rd(d.join("state")) {
            // kernel 0 off,1 listening,2 learning,3 forwarding,4 blocking -> MIB 1 disabled,2 blocking,3 listening,4 learning,5 forwarding
            let (st, en) = match v.as_str() {
                "0" => (1, 2),
                "1" => (3, 1),
                "2" => (4, 1),
                "3" => (5, 1),
                "4" => (2, 1),
                _ => (6, 1),
            };
            t.e(&format!("{p}.3.{k}"), "integer", st.to_string());
            t.e(&format!("{p}.4.{k}"), "integer", en.to_string());
        }
        if let Some(v) = rd(d.join("path_cost")) {
            t.e(&format!("{p}.5.{k}"), "integer", v);
        }
        if let Some(v) = rd(d.join("designated_root")) {
            t.e(&format!("{p}.6.{k}"), "octet", idoct(&v));
        }
        if let Some(v) = rd(d.join("designated_cost")) {
            t.e(&format!("{p}.7.{k}"), "integer", v);
        }
        if let Some(v) = rd(d.join("designated_bridge")) {
            t.e(&format!("{p}.8.{k}"), "octet", idoct(&v));
        }
        if let Some(v) = rd(d.join("designated_port")).and_then(|v| arith(&v)) {
            let dp = format!("{v:04X}");
            let (a, b) = dp.split_at(dp.len() - 2);
            t.e(&format!("{p}.9.{k}"), "octet", format!("{a} {b}"));
        }
        if let (Some(v), Some(r)) = (rd(d.join("port_no")).and_then(|v| arith(&v)), rp.as_deref().and_then(arith)) {
            if v == r {
                root = k;
            }
        }
    }
    t.e(&format!("{s}.7.0"), "integer", root.to_string()); // dot1dBasePort of the root port, 0 = this bridge is root
}

/// Q-BRIDGE dot1qBase, dot1qVlanStaticTable, dot1qPvid from `bridge vlan show` (members = lanN in the bridge)
fn qvlan(cfg: &Cfg, t: &mut T) {
    let q = "1.3.6.1.2.1.17.7.1";
    let mem: HashMap<String, u64> = brif_lans(cfg).into_iter().collect();
    let mx = mem.values().copied().max().unwrap_or(0).max(8);
    let nb = mx.div_ceil(8) as usize;
    let (mut eg, mut un): (BTreeMap<u64, Vec<u8>>, BTreeMap<u64, Vec<u8>>) = (BTreeMap::new(), BTreeMap::new());
    let mut pvid: BTreeMap<u64, u64> = BTreeMap::new();
    let text = run(cfg, "bridge", &["vlan", "show"]).unwrap_or_default();
    let mut cur = String::new();
    for l in text.lines() {
        let w: Vec<&str> = l.split_whitespace().collect();
        let mut i = 0;
        if !l.starts_with([' ', '\t']) {
            let Some(c) = w.first() else { continue };
            cur = c.to_string();
            i = 1;
        }
        let (Some(&n), Some(v)) = (mem.get(&cur), w.get(i).and_then(|x| x.parse::<u64>().ok().filter(|_| x.bytes().all(|c| c.is_ascii_digit())))) else { continue };
        let (b, m) = (((n - 1) / 8) as usize, 128u8 >> ((n - 1) % 8));
        eg.entry(v).or_insert_with(|| vec![0; nb])[b] |= m;
        un.entry(v).or_insert_with(|| vec![0; nb]);
        for x in &w[i + 1..] {
            match *x {
                "Untagged" => un.get_mut(&v).unwrap()[b] |= m,
                "PVID" => {
                    pvid.insert(n, v);
                }
                _ => {}
            }
        }
    }
    let hex = |a: &[u8]| a.iter().map(|b| format!("{b:02X}")).collect::<Vec<_>>().join(" ");
    for (v, e) in &eg {
        t.e(&format!("{q}.4.3.1.1.{v}"), "string", format!("VLAN{v}"));
        t.e(&format!("{q}.4.3.1.2.{v}"), "octet", hex(e));
        t.e(&format!("{q}.4.3.1.3.{v}"), "octet", hex(&vec![0; nb]));
        t.e(&format!("{q}.4.3.1.4.{v}"), "octet", hex(&un[v]));
        t.e(&format!("{q}.4.3.1.5.{v}"), "integer", "1");
    }
    for (n, v) in &pvid {
        t.e(&format!("{q}.4.5.1.1.{n}"), "gauge", v.to_string());
    }
    t.e(&format!("{q}.1.1.0"), "integer", "1");
    t.e(&format!("{q}.1.2.0"), "integer", "4094");
    t.e(&format!("{q}.1.3.0"), "integer", "4094");
    t.e(&format!("{q}.1.4.0"), "gauge", eg.len().to_string());
    t.e(&format!("{q}.1.5.0"), "integer", "2");
}

/// etherStatsTable (RMON-MIB), rx side only: 3 DropEvents (ethtool -S), 4 Octets, 5 Pkts, 7 Multicast, 8 CRCAlign (kernel statistics = ASIC MIB via DSA).
/// ethtool -S has no rx size buckets / broadcast / undersize / oversize / fragments / jabbers: those columns are omitted, never faked.
fn rmon(cfg: &Cfg, t: &mut T) {
    let b = "1.3.6.1.2.1.16.1.1.1";
    let mut lans: Vec<(String, u64)> = fs::read_dir(cfg.net(""))
        .into_iter()
        .flatten()
        .flatten()
        .filter_map(|d| {
            let n = d.file_name().into_string().ok()?;
            let k = n.strip_prefix("lan")?.parse().ok()?;
            Some((n, k))
        })
        .collect();
    lans.sort_by_key(|x| x.1);
    for (n, _) in lans {
        let Some(idx) = ifindex(cfg, &n) else { continue };
        t.e(&format!("{b}.1.{idx}"), "integer", idx.to_string());
        t.e(&format!("{b}.2.{idx}"), "objectid", format!("1.3.6.1.2.1.2.2.1.1.{idx}"));
        t.e(&format!("{b}.20.{idx}"), "string", "monitor");
        t.e(&format!("{b}.21.{idx}"), "integer", "1");
        if let Some(s) = run(cfg, "ethtool", &["-S", &n]) {
            let dr = s.lines().find_map(|l| {
                let mut f = l.split(':');
                (f.next()?.trim() == "DropEvents").then(|| f.next().map(awk_num).unwrap_or(0.0) as u64 % (1 << 32))
            });
            if let Some(d) = dr {
                t.e(&format!("{b}.3.{idx}"), "counter", d.to_string());
            }
        }
        for (c, f) in [(4, "rx_bytes"), (5, "rx_packets"), (7, "multicast"), (8, "rx_crc_errors")] {
            if let Some(v) = rd(cfg.net(&format!("{n}/statistics/{f}"))).and_then(|v| v.parse::<u64>().ok()) {
                t.e(&format!("{b}.{c}.{idx}"), "counter", (v % (1 << 32)).to_string());
            }
        }
    }
}

/// IEEE8023-LAG-MIB (1.2.840.10006.300.43) from kernel bonding in 802.3ad mode: bondN/bonding/ad_* and lanN/bonding_slave/ad_*
fn lag(cfg: &Cfg, t: &mut T) {
    let a = "1.2.840.10006.300.43.1";
    let mut bonds: Vec<String> = fs::read_dir(cfg.net(""))
        .into_iter()
        .flatten()
        .flatten()
        .filter_map(|d| d.file_name().into_string().ok())
        .filter(|n| n.strip_prefix("bond").is_some_and(|r| r.starts_with(|c: char| c.is_ascii_digit())))
        .collect();
    bonds.sort();
    for bn in bonds {
        let g = cfg.net(&format!("{bn}/bonding"));
        if !g.is_dir() || !rd(g.join("mode")).is_some_and(|m| m.starts_with("802.3ad")) {
            continue;
        }
        let Some(ag) = ifindex(cfg, &bn) else { continue };
        let int = |t: &mut T, oid: String, p: &str| {
            if let Some(v) = rd(g.join(p)) {
                t.e(&oid, "integer", v);
            }
        };
        t.e(&format!("{a}.1.1.1.1.{ag}"), "integer", ag.to_string());
        if let Some(v) = rd(cfg.net(&format!("{bn}/address"))) {
            t.e(&format!("{a}.1.1.1.2.{ag}"), "octet", machex(&v));
        }
        int(t, format!("{a}.1.1.1.3.{ag}"), "ad_actor_sys_prio");
        if let Some(v) = rd(g.join("ad_actor_system")) {
            t.e(&format!("{a}.1.1.1.4.{ag}"), "octet", machex(&v));
        }
        t.e(&format!("{a}.1.1.1.5.{ag}"), "integer", "1");
        let ak = rd(g.join("ad_actor_key"));
        if let Some(k) = &ak {
            t.e(&format!("{a}.1.1.1.6.{ag}"), "integer", k.clone());
            t.e(&format!("{a}.1.1.1.7.{ag}"), "integer", k.clone());
        }
        if let Some(v) = rd(g.join("ad_partner_mac")) {
            t.e(&format!("{a}.1.1.1.8.{ag}"), "octet", machex(&v));
        }
        int(t, format!("{a}.1.1.1.10.{ag}"), "ad_partner_key");
        let agg = rd(g.join("ad_aggregator"));
        let mut members = BTreeSet::new();
        for s in rd(g.join("slaves")).unwrap_or_default().split_whitespace() {
            let Some(pi) = ifindex(cfg, s) else { continue };
            let sl = cfg.net(&format!("{s}/bonding_slave"));
            t.e(&format!("{a}.2.1.1.1.{pi}"), "integer", pi.to_string());
            if let Some(k) = &ak {
                t.e(&format!("{a}.2.1.1.4.{pi}"), "integer", k.clone());
                t.e(&format!("{a}.2.1.1.5.{pi}"), "integer", k.clone());
            }
            let mut att = 0;
            if agg.is_some() && rd(sl.join("ad_aggregator_id")) == agg {
                att = ag;
                members.insert(pi);
            }
            t.e(&format!("{a}.2.1.1.13.{pi}"), "integer", att.to_string());
            for (col, f) in [(21, "ad_actor_oper_port_state"), (23, "ad_partner_oper_port_state")] {
                if let Some(v) = rd(sl.join(f)).and_then(|v| arith(&v)) {
                    t.e(&format!("{a}.2.1.1.{col}.{pi}"), "octet", format!("{v:02X}"));
                }
            }
        }
        // dot1dAdAggPortListPorts: bit per member ifIndex, ifIndex 1 = 0x80 of the first octet, >= 1 octet
        let nb = members.iter().max().map_or(1, |m| ((m - 1) / 8 + 1) as usize);
        let mut o = vec![0u8; nb];
        for m in &members {
            o[((m - 1) / 8) as usize] |= 128 >> ((m - 1) % 8);
        }
        t.e(&format!("{a}.1.2.1.1.{ag}"), "octet", o.iter().map(|b| format!("{b:02X}")).collect::<Vec<_>>().join(" "));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dbm_matches_awk() {
        assert_eq!(dbm("500"), -301);
        assert_eq!(dbm("1000"), 0);
        assert_eq!(dbm("100"), -1000);
        assert_eq!(dbm("0"), -4000);
        assert_eq!(dbm("13"), -1886);
    }
    #[test]
    fn id_and_arith() {
        assert_eq!(idoct("8000.02000000aabb"), "80 00 02 00 00 00 AA BB");
        assert_eq!(arith("0x2"), Some(2));
        assert_eq!(arith("32769"), Some(32769));
        assert_eq!(arith("010"), Some(8));
        assert_eq!(arith("zz"), None);
        assert_eq!(machex("02:00:00:00:00:b1"), "02 00 00 00 00 B1");
    }
    #[test]
    fn fdb_rules() {
        let ports: HashSet<String> = ["lan1", "lan2"].iter().map(|s| s.to_string()).collect();
        let t = "aa:bb:cc:dd:ee:01 dev lan1 vlan 1 master br\n\
                 aa:bb:cc:dd:ee:01 dev lan1 vlan 1 self\n\
                 aa:bb:cc:dd:ee:01 dev lan1 vlan 20 master br\n\
                 33:33:00:00:00:01 dev lan1 self permanent\n\
                 aa:bb:cc:dd:ee:03 dev lan5 vlan 1 master br\n\
                 02:00:00:aa:bb:cc dev lan2 vlan 1 master br permanent\n";
        let v = parse_fdb(t, &ports);
        assert_eq!(v.len(), 3);
        assert_eq!((v[1].vlan, v[1].port), (20, 1));
        assert!(v[2].perm);
    }
    #[test]
    fn awk_prefix() {
        assert_eq!(awk_num(" 4294967297"), 4294967297.0);
        assert_eq!(awk_num("12abc"), 12.0);
        assert_eq!(awk_num("x"), 0.0);
    }
}
