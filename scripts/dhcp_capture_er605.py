#!/usr/bin/env python3
"""One DHCP DISCOVER/REQUEST to the house router from a throwaway netns+macvlan, then RELEASE and teardown (#215).

Host network config is untouched. Needs sudo -n. Log: tmp/logs/dhcp_capture_er605.log.
Timeouts: DORA on a LAN is ms; udhcpc 1 try, 4 s wait; hard limit 10 s. tcpdump ready wait 3 s.
"""
import argparse, os, random, subprocess, sys, time
from pathlib import Path

NS = "st1008f-dhcp"
MV = "mvdhcp"


def repo():
    env = os.environ.get("ST1008F_REPO")
    if env:
        return Path(env)
    try:
        return Path(subprocess.check_output(["git", "rev-parse", "--show-toplevel"], text=True).strip())
    except Exception:
        return Path(__file__).resolve().parent.parent


ROOT = repo()
LOG = ROOT / "tmp/logs/dhcp_capture_er605.log"
LOG.parent.mkdir(parents=True, exist_ok=True)
_lf = open(LOG, "a")


def log(msg):
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line)
    _lf.write(line + "\n")
    _lf.flush()


def sh(args, check=True, **kw):
    r = subprocess.run(["sudo", "-n"] + args, capture_output=True, text=True, **kw)
    log(f"$ {' '.join(args)} -> {r.returncode} {r.stderr.strip()}")
    if check and r.returncode:
        raise RuntimeError(f"{args} failed")
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--nic", default="enp5s0", help="house-LAN NIC (NOT enp6s0)")
    a = ap.parse_args()
    mac = "02:%02x:%02x:%02x:%02x:%02x" % tuple(random.randrange(256) for _ in range(5))
    log(f"start nic={a.nic} mac={mac}")
    sh(["ip", "netns", "del", NS], check=False)
    dump = None
    try:
        sh(["ip", "netns", "add", NS])
        sh(["ip", "link", "add", MV, "link", a.nic, "type", "macvlan", "mode", "bridge"])
        sh(["ip", "link", "set", MV, "address", mac, "netns", NS])
        sh(["ip", "-n", NS, "link", "set", "lo", "up"])
        sh(["ip", "-n", NS, "link", "set", MV, "up"])
        tmp = ROOT / "tmp"
        pcap_err = tmp / "dhcp_capture_tcpdump.err"
        with open(tmp / "dhcp_capture_tcpdump.txt", "w") as out, open(pcap_err, "w") as err:
            td = subprocess.Popen(["sudo", "-n", "ip", "netns", "exec", NS, "tcpdump", "-i", MV, "-n", "-l",
                                   "-vvv", "-c", "4", "udp and (port 67 or port 68)"], stdout=out, stderr=err)
            t0 = time.time()
            while "listening" not in pcap_err.read_text() and time.time() - t0 < 3:
                time.sleep(0.05)
            r = subprocess.run(["sudo", "-n", "ip", "netns", "exec", NS, "udhcpc", "-i", MV, "-f", "-n", "-q", "-R",
                                "-t", "1", "-T", "4", "-s", "/usr/bin/true",
                                "-O", "dns", "-O", "domain", "-O", "ntpsrv", "-O", "router", "-O", "lease",
                                "-O", "search", "-O", "119", "-O", "subnet", "-O", "hostname"],
                               capture_output=True, text=True, timeout=10)
            dump = r.stdout
            log(f"udhcpc rc={r.returncode}\n--stderr--\n{r.stderr}\n--env--\n{r.stdout}")
            try:
                td.wait(timeout=2)
            except subprocess.TimeoutExpired:
                subprocess.run(["sudo", "-n", "pkill", "-f", f"tcpdump -i {MV}"])
        log("--tcpdump--\n" + (tmp / "dhcp_capture_tcpdump.txt").read_text())
    except Exception as e:
        log(f"ERROR {e!r}")
    finally:
        sh(["pkill", "-f", f"tcpdump -i {MV}"], check=False)
        sh(["ip", "netns", "del", NS], check=False)
        left = subprocess.run(["ip", "netns", "list"], capture_output=True, text=True).stdout
        log(f"teardown done; netns left: {NS in left}")
    return 0 if dump is not None else 1


if __name__ == "__main__":
    sys.exit(main())
