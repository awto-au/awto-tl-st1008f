/* SPDX-License-Identifier: GPL-2.0+ */
/* Shared bits of the `rtk` command (cmd_rtk*.c, rtk_*.c). */

#ifndef __RTK_H
#define __RTK_H

#include <linux/bitops.h>
#include <asm/io.h>
#include <linux/types.h>
#include "rtl9300_regs.h"

#define NCAGES		8
#define SW_BASE		0xbb000000UL	/* switch core, KSEG1 */
#define GPIO_DAT	((ulong)RTL9300_PABCD_DAT)
#define NPORTS		29		/* SDK ports 0-27 + CPU 28 */
#define CPU_PORT	28

static inline u32 sw_r(u32 off)
{
	return __raw_readl((void __iomem *)(SW_BASE + off));
}

static inline void sw_w(u32 off, u32 v)
{
	__raw_writel(v, (void __iomem *)(SW_BASE + off));
}

static inline void sw_rmw(u32 off, u32 mask, u32 set)
{
	sw_w(off, (sw_r(off) & ~mask) | set);
}

/* SPI_CTRL1 pinmux: GPIO_SPI_SEL [13] (GPIO3-5), GPIO6_CSB1_SEL [11], GPIO7_CSB0_SEL [10].
 * Stock `rtk network on` sets [13]: cage 4-6 MOD-DEF0 then read "present" when empty (#29).
 * Nothing on this board uses the switch-core SPI master (docs/BUS-SCAN.md). */
#define SPI_CTRL1		RTL9300_SPI_CTRL1
#define SPI_CTRL1_PINMUX	(BIT(13) | BIT(11) | BIT(10))
static inline void rtk_presence_pins_gpio(void)
{
	sw_rmw(SPI_CTRL1, SPI_CTRL1_PINMUX, 0);
}

/* cage 1..8 <-> SDK port / SerDes id (docs/hardware.md port table) */
extern const u8 rtk_cage_port[NCAGES];
static inline int rtk_cage_sds(int cage)
{
	return cage + 1;
}

/* SDK port exists (cage ports + CPU port) */
bool rtk_port_exists(unsigned int port);

struct udevice;
struct gpio_desc;
struct udevice *rtk_chip(int bus, int addr);

#define EXP_BUS		8	/* i2c alias of the laser expander bus */
#define EXP_ADDR	0x38
#define EXP_OUT		1	/* TCA9534A: 0 in, 1 out, 2 polarity, 3 config (1 = input) */
#define EXP_CFG		3
int rtk_gpio_line(int pin, struct gpio_desc *d);

/* stock `Usage:` block, returns CMD_RET_FAILURE */
int rtk_usage(void);

/* rtk_sds.c: SerDes indirect access (RTL930x), 0 = ok */
int rtk_sds_read(unsigned int sds, unsigned int page, unsigned int reg, u16 *val);
int rtk_sds_write(unsigned int sds, unsigned int page, unsigned int reg, u16 val);
int rtk_sds_mode(unsigned int sds);	/* SDS_MODE_SEL field, -1 if sds has none */

/* rtk_stock.c: stock-named verbs; each returns the stock return value */
int rtk_unit(int argc, char *const argv[]);
int rtk_port_admin(int argc, char *const argv[]);
int rtk_show(int argc, char *const argv[]);
int rtk_comboport(int argc, char *const argv[]);
int rtk_ext(int argc, char *const argv[]);
int rtk_phyreg(int argc, char *const argv[]);
int rtk_phymmd(int argc, char *const argv[]);
int rtk_sdsreg(int argc, char *const argv[]);
int rtk_macsds(int argc, char *const argv[]);
int rtk_board(int argc, char *const argv[]);
int rtk_ledtest(int argc, char *const argv[]);
int rtk_not_yet(const char *what);

void rtk_mac_mode_set(unsigned int sds, u32 val);	/* SDS_MODE_SEL field */

/* rtk_net.c: stock stage-4 verbs (network, 10g, macsds, port-isolation) */
int rtk_network(int argc, char *const argv[]);
int rtk_10g(int argc, char *const argv[]);
int rtk_macsds_apply(unsigned int sds, unsigned int mode);
int rtk_port_isolation(int argc, char *const argv[]);
int rtk_sdsdump(int argc, char *const argv[]);
bool rtk_net_is_on(void);
void rtl930x_eth_clock_pause(void);	/* around a clock change: NIC DMA off (#223) */
void rtl930x_eth_clock_resume(void);
void rtk_iso_guard(void);	/* cages forward to the CPU port only (cage loop #19) */
void rtk_guard_after_stock(void);	/* iso guard + ports enabled, if stock network on ran */
const char *rtk_media_name(int port);

/* rtk_sfpmode.c: SerDes interface Linux would pick for the module (sfp-bus.c, sfp.c quirks) */
enum rtk_if { RTK_IF_NA, RTK_IF_100BX, RTK_IF_1000BX, RTK_IF_SGMII, RTK_IF_2500BX, RTK_IF_10GR };
extern const char *const rtk_if_name[];
int rtk_sfp_iface(int cage, const char **why);	/* enum rtk_if, -1 = no module / unreadable */

/* cmd_rtk.c: A0 bytes 0-95 with the read fallbacks and the Cisco space-padding fix-up */
int rtk_sfp_read_id(int cage, u8 *id);
int rtk_sfp_read_a2(int cage, u8 *a2);	/* A2 bytes 0-127, 0 = ok */
int rtk_sfp_present(int cage);		/* MOD-DEF0: 1 present, 0 absent, -1 no GPIO */

/* rtk_storm.c: storm control + loop guard (#111) */
void rtk_storm_defaults(void);
int rtk_storm(int argc, char *const argv[]);
int rtk_loopdetect(int argc, char *const argv[]);

/* rtk_spg.c: Smart Packet Generator (#70, docs/SPG.md) */
int rtk_spg(int argc, char *const argv[]);
int rtk_cage_lit(int cage, char *why, int n);	/* 1 = lit or unknown (fail-safe), 0 = dark */
void rtk_cage_up(int cage);	/* rtk_net.c: SerDes on with the module's media (linkcheck) */
void rtk_network_open(void);	/* rtk_net.c: chip construct + guards, no cage, quiet (window scan, #222) */
void rtk_network_open_done(void);
int rtk_sfp_phy_link(int cage);	/* rtk_linkcheck.c: 88E1111 copper link, -1 unreadable */
u32 rtk_cage_dark_mask(void);	/* rtk_linkcheck.c: BIT(cage - 1) = fibre with no far-end light; lasers left off */
int rtk_cage_link_wait(int cage, ulong limit_ms);	/* ms until MAC link up, -1 after limit_ms */
void rtk_cage_down(int cage);
bool rtk_cage_is_sgmii(int cage);
extern bool rtk_quiet;		/* cmd_rtk.c copper PHY success line off in the window path */
void rtk_port_admin_set(unsigned int port, bool en);	/* rtk_stock.c: `rtk port enable|disable` without the text */

/* cmd_rtk.c: 88E1111 copper module PHY as Linux marvell.c sets it for SGMII (mode, soft reset, autoneg restart); 0 = done or not that PHY */
int rtk_sfp_copper_phy_init(int cage);
/* cmd_rtk.c: 88E1111 init still in place? lost -> re-init; same check as Linux 300-53 (#188) */
void rtk_sfp_copper_phy_check(int cage);

/* rtk_sfppower.c: declared module power vs board budget (#30); warn only */
int rtk_sfp_power_mw(const u8 *id, const char **why);
int rtk_sfp_budget_mw(void);
int rtk_sfp_power_sum(bool verbose);	/* prints total (+ per cage), WARNING if over; mW */

/* rtk_ours.c: commands that do not exist on the stock loader */
int rtk_port_status(int argc, char *const argv[]);
int rtk_mode(int argc, char *const argv[]);
int rtk_temp(int argc, char *const argv[]);
int rtk_ours_help(void);

/* rtk_sdstest.c: `rtk sds` SerDes test tools (#74) */
int rtk_sds_cmd(int argc, char *const argv[]);
/* rtl930x_eth.c: loop probe for `rtk linkcheck` (rtk_linkcheck.c) */
int rtl930x_eth_loop_probe(int cage, const u8 *magic, int mlen, unsigned int wait_ms, u32 *hits);
int rtk_linkcheck(int argc, char *const argv[]);
int rtk_sfpwatch(int argc, char *const argv[]);	/* rtk_linkcheck.c: Linux 300-73 watch on one cage (#200) */
void rtl930x_eth_quiesce(void);

/* rtk_led.c: port LEDs (3x8 matrix), boot snake, error latch; rtk_net.c: LED engine config */
int rtk_led(int argc, char *const argv[]);
void rtk_led_error(const char *why);
void rtk_led_fallback(const char *why);
void rtk_led_snapshot(void);
void rtk_led_boot_start(int bootdelay_s);
void rtk_led_config(void);
/* rtk_send.c: `rtk send` (hidden stock verb) + rtl930x_eth.c helper */
int rtk_send(int argc, char *const argv[]);
int rtl930x_eth_send_frames(int cage, u8 *frame, int len, unsigned int count, unsigned int max_ms,
			    unsigned int rx_ms, u32 *sent, u32 *rx);
/* rtk_dss.c: die speed sensor table (CONFIG_CMD_ST1008F_DSS) */
int rtk_dss(int argc, char *const argv[]);
/* rtk_crypto.c: SoC crypto engine probe / KAT / bench (#62) */
int rtk_crypto(int argc, char *const argv[]);

/* board.c: mode switch boot policy (#46); 1-3 = M1-M3, 0 = invalid (treated as M1) */
int st1008f_boot_mode(u32 *pins);
const char *st1008f_mode_name(int mode);

/* bootsel.c: chained-boot selection primary/fallback (#73); sets bootcmd */
int st1008f_bootsel(int mode);
/* value of `var` in the stock flash env (CRC-checked), or NULL */
char *st1008f_stock_env(const char *var, char *out, int len);

/* clocks.c: turbo profile in MHz, 0 = keep (#46, #105); check = NULL when every value is supported */
struct otto_turbo {
	u32 cpu, ddr, lx, sram, swcore;	/* MHz, 0 = keep */
	u32 spi;		/* 25 = stock 25.5 MHz, 122 = 122.5 MHz, 0 = keep */
	u32 swcore_xp;		/* 1 = experimental swcore values allowed */
	u32 sedram_set, sedram;	/* sedram=0|1: CMUCR_OC0 SE_DRAM (bit 9) written from SRAM after CPU/DDR (#160) */
};
void otto_turbo_live(struct otto_turbo *t);
const char *otto_turbo_check(const struct otto_turbo *t);
int otto_turbo(const struct otto_turbo *t);

#endif
