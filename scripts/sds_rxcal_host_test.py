#!/usr/bin/env python3
"""sds_rxcal_host_test — run the shared RTL930x RX calibration (shared/rtl930x-sds-rxcal) on the host, every lane.

- Mock SerDes register file behind rtpcs_sds_ops; lanes set up by rtpcs_rxcal_ctrl_init() (what U-Boot uses).
- Every lane 2..9 calibrates without touching a lane whose ops/ctrl is unset (0449e61: odd lane wrote its NULL even partner).
- Control: odd lane with only itself set up must be caught (proves the test sees the bug class).
Usage: sds_rxcal_host_test.py    Log: tmp/logs/sds_rxcal_host_test.log
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "shared/rtl930x-sds-rxcal"
WORK = ROOT / "tmp/sds_rxcal_host_test"
LOG = ROOT / "tmp/logs/sds_rxcal_host_test.log"
# gcc of one ~1500-line unit: ~1 s cold on this box; run: mock calibration of 8 lanes, well under 1 s
BUILD_S, RUN_S = 30, 10

MAIN = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <stdbool.h>
#include <errno.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32;
#define BIT(n) (1u << (n))
#define GENMASK(h, l) (((~0u) << (l)) & (~0u >> (31 - (h))))
#define FIELD_GET(m, v) (((v) & (m)) >> __builtin_ctz(m))
#define FIELD_PREP(m, v) (((v) << __builtin_ctz(m)) & (m))
#define ENOTSUPP 524
#define msleep(ms) do { } while (0)
#define usleep_range(a, b) do { } while (0)
#include "rtl930x_sds_rxcal_stub.h"

static u16 regs[10][64][32];
static struct rtpcs_ctrl ctrl;
static struct rtpcs_serdes sds[10];
static int bad;

static void chk(struct rtpcs_serdes *s)
{
	if (s->ops == NULL || s->ctrl != &ctrl) {
		printf("UNSET lane %u touched\n", s->id);
		bad++;
	}
}
static int m_read(struct rtpcs_serdes *s, enum rtpcs_page p, int r, int hi, int lo)
{
	chk(s);
	return (regs[s->id][p & 63][r & 31] >> lo) & (0xffffu >> (15 - hi + lo));
}
static int m_write(struct rtpcs_serdes *s, enum rtpcs_page p, int r, int hi, int lo, u16 v)
{
	u16 m = (0xffffu >> (15 - hi + lo)) << lo;

	chk(s);
	regs[s->id][p & 63][r & 31] = (regs[s->id][p & 63][r & 31] & ~m) | ((v << lo) & m);
	return 0;
}
static int m_write_mask(struct rtpcs_serdes *s, enum rtpcs_page p, int r, u16 mask, u16 v)
{
	chk(s);
	regs[s->id][p & 63][r & 31] = (regs[s->id][p & 63][r & 31] & ~mask) | (v & mask);
	return 0;
}
static const struct rtpcs_sds_ops ops = { .read = m_read, .write = m_write, .write_mask = m_write_mask };

#include "rtl930x_sds_rxcal.c"

static int run(unsigned int lane, int all)
{
	memset(sds, 0, sizeof(sds));
	bad = 0;
	rtpcs_rxcal_ctrl_init(&ctrl, sds, 10, &ops);
	if (!all)	/* the old U-Boot glue set up only the calibrated lane: mark the rest unset */
		for (unsigned int i = 0; i < 10; i++)
			if (i != lane)
				sds[i].ctrl = NULL;
	sds[lane].hw_mode = RTPCS_SDS_MODE_10GBASER;
	sds[lane].attachment = RTPCS_SDS_ATTACH_FIBER;
	sds[lane].rxcal_tries = 1;
	rtpcs_930x_sds_rx_calibrate(&sds[lane]);
	return bad;
}

int main(void)
{
	int fails = 0;

	for (unsigned int lane = 2; lane < 10; lane++) {
		int b = run(lane, 1);
		printf("%s: lane %u, all lanes set up: %d unset accesses\n", b ? "FAIL" : "PASS", lane, b);
		fails += b != 0;
	}
	int b = run(7, 0);
	printf("%s: control, lane 7 with only itself set up: %d unset accesses (must be > 0)\n", b ? "PASS" : "FAIL", b);
	fails += b == 0;
	return fails ? 1 : 0;
}
"""


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def main() -> int:
    WORK.mkdir(parents=True, exist_ok=True)
    (WORK / "main.c").write_text(MAIN)
    exe = WORK / "rxcal_test"
    try:
        b = subprocess.run(["gcc", "-std=gnu11", "-O1", "-w", "-I", str(SRC), "-o", str(exe), str(WORK / "main.c")],
                           capture_output=True, text=True, timeout=BUILD_S)
    except subprocess.TimeoutExpired:
        log(f"FAIL: gcc exceeded {BUILD_S} s")
        return 1
    if b.returncode:
        log("FAIL: build\n" + b.stderr[-3000:])
        return 1
    try:
        r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=RUN_S)
    except subprocess.TimeoutExpired:
        log(f"FAIL: calibration run exceeded {RUN_S} s (mock poll loop never ends?)")
        return 1
    for line in (r.stdout + r.stderr).splitlines():
        log(line)
    log(f"{'PASS' if r.returncode == 0 else 'FAIL'}: sds_rxcal_host_test rc {r.returncode}")
    return 0 if r.returncode == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
