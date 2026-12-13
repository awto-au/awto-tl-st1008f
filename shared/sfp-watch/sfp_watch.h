/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * sfp_watch: hung-SFP-link decision core shared by U-Boot and Linux (#200, #83).
 * No I/O, no allocation, no OS calls: the caller samples one port every tick and performs the reset itself.
 * Linux user: 300-73 (phylink.c); U-Boot user: cmd_rtk.c `rtk sfpwatch`. Spec: docs/hardware.md#sfp-watch-in-the-driver.
 * Edit only here; build scripts copy it (never edit a copy).
 */
#ifndef SFP_WATCH_H
#define SFP_WATCH_H

#include <linux/types.h>

/* Tick = phylib's PHY_STATE_TIME (1 s); the caller steps once per tick with a monotonic ms clock. */
#define SFPW_TICK_MS		1000
/* (a) carrier up, PHY unreadable: 3 consecutive failed probes (script STUCK) = verdict 3 s after the first failure */
#define SFPW_A_CHECKS		3
/* (b) DDM sample every 5 s (I2C cost, script NIC_S); 3 samples = 15 s, above the ~7 s partner link-up windows (#208) */
#define SFPW_B_PERIOD_MS	5000
#define SFPW_B_CHECKS		3
#define SFPW_B_DETECT_MS	(SFPW_B_PERIOD_MS * SFPW_B_CHECKS)
#define SFPW_RX_LIVE_UW		5
/* (c) active = >= 1 rx packet/s over the previous 60 s window with no 10 s silence inside it; silent = no rx packet
 * for 10 s (owner 2026-12-13). The first window after carrier up is settle time (link-up RSTP/ARP/LLDP burst, sw2-lan5). */
#define SFPW_C_WINDOW_MS	60000
#define SFPW_C_ACTIVE_PKTS	60
#define SFPW_C_SILENT_MS	10000
/* resets of one port without the link staying up in between; script GIVEUP */
#define SFPW_GIVEUP		4
/* carrier must hold this long, with no trigger condition, before the reset count clears = (b) detection time */
#define SFPW_CLEAR_MS		SFPW_B_DETECT_MS

enum sfpw_ev {
	SFPW_NONE,
	SFPW_RESET_A,		/* carrier up, PHY unreadable */
	SFPW_RESET_B,		/* RX light, no carrier (rate-limited) */
	SFPW_RESET_C,		/* active port, carrier up, rx silent */
	SFPW_GIVEUP_EV,		/* limit reached: no more resets until carrier holds / admin cycle / module change */
};

struct sfpw_in {
	u32 now_ms;
	bool admin_up;
	bool carrier;
	bool has_phy;		/* a module PHY is attached */
	int phy_ok;		/* PHY probe this tick: 1 readable, 0 unreadable, -1 not probed */
	int rx_uw;		/* DDM RX power sample this tick (uW), -1 = no fresh sample */
	u64 rx_packets;
};

struct sfpw_state {
	bool phy_seen;			/* PHY readable once since the module appeared */
	bool gaveup, carrier_prev, active;
	u32 a_cnt, b_cnt, cres, win_n;		/* consecutive failed probes / light samples; resets without a hold */
	u32 last_reset_ms, up_since_ms, win_start_ms, last_rx_ms, max_gap_ms;
	u64 win_pkts, last_pkts;
	/* counters since boot, read by the caller for sysfs/debugfs */
	u32 n_reset_a, n_reset_b, n_reset_c, n_giveup;
};

static inline void sfpw_clear(struct sfpw_state *w, u32 now_ms)
{
	w->a_cnt = w->b_cnt = w->cres = 0;
	w->gaveup = w->active = false;
	w->carrier_prev = false;
	w->up_since_ms = w->win_start_ms = w->last_rx_ms = now_ms;
	w->last_reset_ms = now_ms;
	w->max_gap_ms = 0;
}

/* module removed or replaced: forget the port's PHY/back-off state (counters since boot stay) */
static inline void sfpw_module_changed(struct sfpw_state *w, u32 now_ms)
{
	w->phy_seen = false;
	sfpw_clear(w, now_ms);
}

static inline bool sfpw_after(u32 now, u32 then, u32 span)
{
	return (u32)(now - then) >= span;
}

static inline enum sfpw_ev sfpw_fire(struct sfpw_state *w, const struct sfpw_in *in, enum sfpw_ev ev)
{
	if (w->cres >= SFPW_GIVEUP) {
		if (w->gaveup)
			return SFPW_NONE;
		w->gaveup = true;
		w->n_giveup++;
		return SFPW_GIVEUP_EV;
	}
	w->cres++;
	w->last_reset_ms = in->now_ms;
	w->a_cnt = w->b_cnt = 0;
	w->carrier_prev = false;	/* the caller drops the link: next carrier-up restarts the hold and window */
	if (ev == SFPW_RESET_A)
		w->n_reset_a++;
	else if (ev == SFPW_RESET_B)
		w->n_reset_b++;
	else
		w->n_reset_c++;
	return ev;
}

/* One tick. Returns the action the caller must take (reset = link down/up; log; counters are in *w). */
static inline enum sfpw_ev sfpw_step(struct sfpw_state *w, const struct sfpw_in *in)
{
	bool trig_a = false, trig_b = false, trig_c = false;

	if (!in->admin_up) {		/* admin down/up is a manual reset: start clean */
		sfpw_clear(w, in->now_ms);
		return SFPW_NONE;
	}

	if (in->carrier && !w->carrier_prev) {
		w->up_since_ms = in->now_ms;
		w->win_start_ms = in->now_ms;
		w->win_pkts = w->last_pkts = in->rx_packets;
		w->last_rx_ms = in->now_ms;
		w->max_gap_ms = 0;
		w->win_n = 0;
		w->active = false;
	}
	w->carrier_prev = in->carrier;

	/* (a) carrier up, copper PHY seen before, probe fails SFPW_A_CHECKS times in a row */
	if (in->phy_ok == 1)
		w->phy_seen = true;
	if (in->carrier && in->has_phy && w->phy_seen && in->phy_ok == 0)
		w->a_cnt++;
	else if (in->phy_ok >= 0 || !in->carrier)
		w->a_cnt = 0;

	/* (c) rx accounting while carrier is up */
	if (in->carrier) {
		if (in->rx_packets != w->last_pkts) {
			if ((u32)(in->now_ms - w->last_rx_ms) > w->max_gap_ms)
				w->max_gap_ms = in->now_ms - w->last_rx_ms;
			w->last_pkts = in->rx_packets;
			w->last_rx_ms = in->now_ms;
		}
		if (sfpw_after(in->now_ms, w->win_start_ms, SFPW_C_WINDOW_MS)) {
			if ((u32)(in->now_ms - w->last_rx_ms) > w->max_gap_ms)
				w->max_gap_ms = in->now_ms - w->last_rx_ms;
			w->active = w->win_n++ && (in->rx_packets - w->win_pkts) >= SFPW_C_ACTIVE_PKTS &&
				    w->max_gap_ms < SFPW_C_SILENT_MS;
			w->win_start_ms = in->now_ms;
			w->win_pkts = in->rx_packets;
			w->max_gap_ms = 0;
		}
		trig_c = w->active && sfpw_after(in->now_ms, w->last_rx_ms, SFPW_C_SILENT_MS);
	}

	/* (b) light, no carrier, no module PHY: one count per fresh DDM sample */
	if (!in->carrier && !in->has_phy && in->rx_uw >= 0) {
		if (in->rx_uw >= SFPW_RX_LIVE_UW)
			w->b_cnt++;
		else
			w->b_cnt = 0;
	} else if (in->carrier || in->has_phy) {
		w->b_cnt = 0;
	}

	trig_a = w->a_cnt >= SFPW_A_CHECKS;
	trig_b = w->b_cnt >= SFPW_B_CHECKS;

	/* hold clears the reset count: carrier up for SFPW_CLEAR_MS with no trigger pending */
	if (in->carrier && !trig_a && !trig_c && w->a_cnt == 0 &&
	    sfpw_after(in->now_ms, w->up_since_ms, SFPW_CLEAR_MS)) {
		w->cres = 0;
		w->gaveup = false;
	}

	if (trig_a) {
		/* rx flowing = the link works and only the PHY register read fails: a reset would cut traffic */
		if ((u32)(in->now_ms - w->last_rx_ms) < SFPW_A_CHECKS * SFPW_TICK_MS)
			return SFPW_NONE;
		return sfpw_fire(w, in, SFPW_RESET_A);
	}
	if (trig_c)
		return sfpw_fire(w, in, SFPW_RESET_C);
	if (trig_b) {
		/* the k-th reset without a carrier hold waits 2^(k-1) detection times: a dead far end is not fixed by us */
		u32 wait = w->cres ? SFPW_B_DETECT_MS << (w->cres - 1) : 0;

		if (w->cres && !sfpw_after(in->now_ms, w->last_reset_ms, wait))
			return SFPW_NONE;
		return sfpw_fire(w, in, SFPW_RESET_B);
	}
	return SFPW_NONE;
}

#endif
