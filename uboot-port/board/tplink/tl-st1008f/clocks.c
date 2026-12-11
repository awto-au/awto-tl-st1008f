// SPDX-License-Identifier: GPL-2.0+
/*
 * `clocks`: decode of the PLLs and DDR3 timing registers (docs/CLOCKS.md).
 * `clocks set cpu|mem ... force`: PLL changes run from SRAM with the code I-cache locked.
 * ft_board_setup(): writes the decoded rates into the kernel DTB (no Linux clock driver needed).
 */

#include <command.h>
#include <cpu_func.h>
#include <dm.h>
#include <ns16550.h>
#include <fdt_support.h>
#include <malloc.h>
#include <serial.h>
#include <time.h>
#include <linux/delay.h>
#include <asm/addrspace.h>
#include <asm/global_data.h>
#include <asm/io.h>
#include <asm/mipsregs.h>
#include <linux/bitfield.h>
#include <linux/kernel.h>
#include <linux/libfdt.h>
#include <mach/otto.h>
#include "ddr_sram.h"
#include "rtk.h"

DECLARE_GLOBAL_DATA_PTR;

#define R(a)	__raw_readl((void __iomem *)(a))
#define F(v, h, l)	((u32)FIELD_GET(GENMASK(h, l), v))

static void khz(const char *name, u32 v)
{
	if (v % 1000)
		printf("%s %u.%03u MHz", name, v / 1000, v % 1000);
	else
		printf("%s %u MHz", name, v / 1000);
}

/* clocks of n at mem_khz, in 0.1 ns */
static u32 dns(u32 n, u32 mem_khz)
{
	return n * 10000 / max(mem_khz / 1000, 1U);
}

/*
 * DRAM MR0/MR2 as DMCR words, derived from DTR0 by the stock SPL rule [BIN 0x9fc01120, SDK
 * _DTR_DDR3_MRS_setting]: CL = CAS_PHY 3:0 + 1, WR from tWR 27:24, CWL from 23:20; BL8, PD fast.
 * MR1 0x0004 (RZQ/6, RTT_NOM RZQ/4) and MR3 0 never change. -EINVAL outside the SPL's table.
 */
#define DMCR_MR(n)	((u32)BIT(20) | (n) << 16)
static int dram_mrs(u32 dtr0, u32 *mr0, u32 *mr2)
{
	u32 cas = F(dtr0, 3, 0), wr = F(dtr0, 27, 24), cwl = F(dtr0, 23, 20);
	static const u16 wr_code[16] = { [4] = 0x200, [5] = 0x400, [6] = 0x600, [7] = 0x800,
					 [8] = 0xa00, [9] = 0xa00, [11] = 0xc00 };

	if (cas < 4 || cas > 10 || !wr_code[wr] || cwl < 4 || cwl > 7)
		return -EINVAL;
	*mr0 = DMCR_MR(0) | 0x1000 | (cas - 3) << 4 | wr_code[wr];
	*mr2 = DMCR_MR(2) | (cwl - 4) << 3;
	return 0;
}

static void ddr(u32 mem_khz)
{
	u32 mcr = R(0xb8001000), dcr = R(0xb8001004), mr0, mr2, i;
	u32 d0 = R(0xb8001008), d1 = R(0xb800100c), d2 = R(0xb8001010);
	/* DTR fields hold clocks - 1 (Realtek DRAM gen2 memcntlr_setup.c; CWL matches JEDEC) */
	u32 cl = F(d0, 31, 28) + 1, wr = F(d0, 27, 24) + 1, cwl = F(d0, 23, 20) + 1;
	u32 rtp = F(d0, 19, 16) + 1, wtr = F(d0, 15, 12) + 1;
	u32 refi = (F(d0, 11, 8) + 1) << (F(d0, 7, 4) + 5);
	u32 rp = F(d1, 28, 24) + 1, rcd = F(d1, 20, 16) + 1, rrd = F(d1, 12, 8) + 1;
	u32 faw = F(d1, 4, 0) + 1, rfc = F(d2, 27, 20) + 1, ras = F(d2, 17, 12) + 1;
	u32 bits = (F(dcr, 29, 28) + 1) + F(dcr, 25, 24) + (F(dcr, 23, 20) + 11) +
		   (F(dcr, 19, 16) + 8);

	printf("dram DDR%u, %u banks x%u, %u row + %u col bits -> %u MiB (MCR %08x DCR %08x)\n",
	       F(mcr, 31, 28) + 1, 2 << F(dcr, 29, 28), 8 << F(dcr, 25, 24),
	       F(dcr, 23, 20) + 11, F(dcr, 19, 16) + 8, 1U << (bits - 20), mcr, dcr);
	printf("ddr3 clk: CL %u CWL %u tWR %u tRTP %u tWTR %u tRP %u tRCD %u tRRD %u tFAW %u "
	       "tRAS %u tRFC %u tREFI %u\n", cl, cwl, wr, rtp, wtr, rp, rcd, rrd, faw, ras, rfc, refi);
	printf("ddr3 ns:  CL %u.%u tRP %u.%u tRCD %u.%u tRAS %u.%u tRFC %u.%u tREFI %u.%u "
	       "(DTR0 %08x DTR1 %08x DTR2 %08x, CAS_PHY %u)\n",
	       dns(cl, mem_khz) / 10, dns(cl, mem_khz) % 10, dns(rp, mem_khz) / 10,
	       dns(rp, mem_khz) % 10, dns(rcd, mem_khz) / 10, dns(rcd, mem_khz) % 10,
	       dns(ras, mem_khz) / 10, dns(ras, mem_khz) % 10, dns(rfc, mem_khz) / 10,
	       dns(rfc, mem_khz) % 10, dns(refi, mem_khz) / 10, dns(refi, mem_khz) % 10,
	       d0, d1, d2, F(d0, 3, 0));
	if (!dram_mrs(d0, &mr0, &mr2))
		printf("ddr3 dram: CL %u CWL %u (MR0 %04x MR2 %04x from DTR0, stock SPL rule)\n",
		       F(d0, 3, 0) + 1, F(d0, 23, 20) + 1, mr0 & 0x3fff, mr2 & 0x3fff);
	printf("ddr3 ctl: DMCR %08x MPMR0 %08x MPMR1 %08x DACCR %08x DIDER %08x D3ZQCCR %08x\n",
	       R(0xb800101c), R(0xb8001040), R(0xb8001044), R(0xb8001500), R(0xb8001050),
	       R(0xb8001080));
	printf("ddr3 phy: DCSDCR0-3 %08x %08x %08x %08x DWDMOR %08x DWDQSOR %08x\n",
	       R(0xb80015b0), R(0xb80015b4), R(0xb80015b8), R(0xb80015bc), R(0xb80015c0),
	       R(0xb80015c4));
	/* read DQ delay: DACDQ_IDX_RR/FR 0xb8001510/50 + 4 x DQ, cur_tap 12:8 (memcntlr_reg.h) */
	printf("ddr3 dq: RR0 %08x FR0 %08x DCDQMR %08x; cur tap rise/fall DQ0-15:", R(0xb8001510),
	       R(0xb8001550), R(0xb8001590));
	for (i = 0; i < 16; i++)
		printf(" %u/%u", F(R(0xb8001510 + 4 * i), 12, 8), F(R(0xb8001550 + 4 * i), 12, 8));
	puts("\n");
	printf("mem pll: MPCR0-6 %08x %08x %08x %08x %08x %08x %08x\n", R(0xb8000234),
	       R(0xb8000238), R(0xb800023c), R(0xb8000240), R(0xb8000244), R(0xb8000248),
	       R(0xb800024c));
}

extern char otto_cpu_pll_sram[], otto_cpu_pll_sram_end[];
extern char otto_ddr_sram[], otto_ddr_sram_end[];
#define SRAM_RUN	0x9f004000	/* KSEG0 SRAM, clear of the SPL globals 0x9f000b70..bbc */
#define SRAM_CODE_MAX	0x800
#define SRAM_PARAM	0xbf004800	/* KSEG1 SRAM after the code: DDR routine block */
#define SRAMSAR0	RTL9300_CPU_SRAM_SEG0_ADDR	/* SRAM window; stock 0x1f000001 = bus 0x1f000000, enabled */
#define UMSAR0		RTL9300_UMSAR0	/* matching unmapped-memory window; `highmem map` clears both */
#define SRAM_WIN	0x1f000001
#define UART_LSR	RTL9300_UART_LSR
#define LSR_TEMT	BIT(6)

#define CPU_SRAM_ASY_TIMING	RTL9300_CPU_SRAM_ASY_TIMING	/* CPU/SRAM async pulse timing */

struct sram_win {
	u32 sram, um;
	ulong size;
};

/* map SRAM (stock window; `highmem map` clears it), copy code, I fetch-and-lock its lines */
static void *sram_load(struct sram_win *w, const char *start, const char *end)
{
	ulong a;

	w->size = end - start;
	w->sram = R(SRAMSAR0);
	w->um = R(UMSAR0);
	__raw_writel(SRAM_WIN, (void __iomem *)UMSAR0);
	__raw_writel(SRAM_WIN, (void __iomem *)SRAMSAR0);
	__asm__ __volatile__("sync");
	memcpy((void *)SRAM_RUN, start, w->size);
	flush_cache(SRAM_RUN, w->size);
	for (a = SRAM_RUN; a < SRAM_RUN + w->size; a += 32)
		__asm__ __volatile__("cache 0x1c, 0(%0)" : : "r"(a));
	return (void *)SRAM_RUN;
}

static void sram_unload(const struct sram_win *w)
{
	flush_cache(SRAM_RUN, w->size);	/* hit-invalidate also unlocks */
	__raw_writel(w->sram, (void __iomem *)SRAMSAR0);
	__raw_writel(w->um, (void __iomem *)UMSAR0);
	__asm__ __volatile__("sync");
}

/* UART TEMT before a clock change: 16-byte FIFO + shift register = 17 chars x 10 bits at the
 * console baud, x1.25. Expiry = stuck UART: logged, the change goes ahead. */
static void uart_drain(void)
{
	u32 lim = DIV_ROUND_UP(17 * 10 * 1250000U, gd->baudrate) + 1;
	ulong t0 = timer_get_us();

	while (!(__raw_readb((void __iomem *)UART_LSR) & LSR_TEMT))
		if (timer_get_us() - t0 > lim) {
			printf("clocks: UART TEMT not set after %u us (limit %u us at %u baud)\n",
			       (u32)(timer_get_us() - t0), lim, gd->baudrate);
			return;
		}
}

/* docs/CLOCKS.md (a): run the stock sequence from SRAM with the lines locked in the I-cache */
/* PLL_SRAM_CTRL sram_pll_sel for the next CPU change: -1 = keep the live value (#103) */
static int sram_req = -1;

static int cpu_set(u32 e208, u32 e210, u32 relock)
{
	u32 sram_sel = sram_req < 0 ? !!(R(0xb8000700) & BIT(1)) : sram_req;
	u32 (*fn)(u32, u32, u32, u32);
	struct otto_clocks c;
	struct sram_win w;
	u32 left, mhz, asy, sram, ocp, t0, us;

	/* CPU_SRAM_ASY_TIMING 0xb80040f8 (SDK register_map.h, cg.c rules, written on every CPU change):
	 * oc0_sram_pulse [1:0]: OCP0 = CPU/2 < SRAM -> 0, < 2 x SRAM -> 1, else 2; sram_oc0_pulse bit 6 =
	 * SRAM >= OCP0; sram_lx_pulse bit 8 = 3 x LX <= SRAM. 1000 MHz at SRAM 250 = 2: ours never wrote it (#101) */
	mhz = 25 * ((e208 & BIT(2)) ? 4 : 1) * (F(e208, 11, 4) + 2) * 2 / (1 << (e208 & 3)) /
	      (F(e210, 6, 4) + 2);
	otto_clocks_read(&c);
	sram = sram_sel ? 500 : 250;
	ocp = mhz / 2;
	asy = (R(CPU_SRAM_ASY_TIMING) & ~(BIT(8) | BIT(6) | 3)) |
	      (ocp < sram ? 0 : ocp < 2 * sram ? 1 : 2) | (sram >= ocp ? BIT(6) : 0) |
	      (3 * c.lx_khz / 1000 <= sram ? BIT(8) : 0);

	printf("clocks: write 0xbb00e208=0x%08x 0xbb00e210=0x%08x, relock %s\n", e208, e210,
	       relock ? "e220 bit 17" : "e200 bit 30");
	fn = sram_load(&w, otto_cpu_pll_sram, otto_cpu_pll_sram_end);
	uart_drain();
	otto_us_start(c.lx_khz);	/* lock bound in the routine */
	t0 = otto_us_now();
	left = fn(e208, e210, (relock & 1) | sram_sel << 8, asy);
	us = otto_us_since(t0);
	otto_us_stop();
	sram_unload(&w);
	if (!left) {
		printf("clocks: CPU PLL not locked after %u us; CPU left on the alternate clock\n",
		       OTTO_CPU_LOCK_US);
		return CMD_RET_FAILURE;
	}
	printf("clocks: locked after %u us (routine %u us), CPU_SRAM_ASY_TIMING %08x (%u MHz), PLL_SRAM_CTRL %08x (SRAM %u)\n",
	       left - 1, us, R(CPU_SRAM_ASY_TIMING), mhz, R(0xb8000700), sram);
	return 0;
}

#define PLL_E200	0xbb00e200	/* bit 17 LXB_CLK_SEL: 1 = LX on the alternate clock */
/* LX MHz -> DIVN2_LXB code (lx_set): 2450 / (2 x (code + 2)) */
static const u16 lx_pts[] = { [2] = 306, [3] = 245, [4] = 204, [5] = 175 };

#define PLL_E220	0xbb00e220	/* [12:9] DIVN2_LXB: LX = sw vco / (2 x (code + 2)) */

/* hand the console its new LX clock at once (UART divisor follows LX) */
static void uart_follow(void)
{
	struct ns16550_plat *plat;
	struct otto_clocks c;
	struct udevice *dev;

	if (uclass_get_device(UCLASS_SERIAL, 0, &dev))
		return;
	plat = dev_get_plat(dev);
	otto_clocks_read(&c);
	plat->clock = c.lx_khz * 1000;
	serial_setbrg();
}

/* docs/CLOCKS.md "LX at runtime": switch LX, then hand the console its new clock at once */
static int lx_set(u32 code)
{
	struct otto_clocks c;

	otto_clocks_read(&c);
	if (c.sw_vco_khz != 2450000) {	/* lx_pts assume the stock SW VCO */
		puts("clocks: lx codes need SW VCO 2450 (swcore point moves LX itself)\n");
		return CMD_RET_FAILURE;
	}
	if (code < 2 || code > 5) {	/* 5 = 175 MHz stock; 2 = 306 MHz */
		puts("clocks: lx code 2..5 only\n");
		return CMD_RET_USAGE;
	}
	printf("clocks: 0xbb00e220[12:9] = %u via LXB_CLK_SEL; console follows\n", code);
	uart_drain();
	__raw_writel(R(PLL_E200) | BIT(17), (void __iomem *)PLL_E200);
	__raw_writel((R(PLL_E220) & ~GENMASK(12, 9)) | (code << 9), (void __iomem *)PLL_E220);
	__raw_writel(R(PLL_E200) & ~BIT(17), (void __iomem *)PLL_E200);
	__asm__ __volatile__("sync");
	uart_follow();
	otto_clocks_read(&c);
	printf("clocks: lx now %u kHz, uart clock updated\n", c.lx_khz);
	return 0;
}

/* Switch-core clock = sw vco / (2 x (code + 2)) (docs/CLOCKS.md); #148.
 * vco MHz = 50 x (e214 NCODE + 2); lx/nor = e220 DIVN2_LXB/_SPI_NOR codes proven with that VCO,
 * lx 0 = recode LX near the live/requested rate. Code 0 (612) wedges forwarding: xp only. */
static const struct { u16 mhz, vco; u8 code, lx, nor; bool xp; } swc_pts[] = {
	{ 245, 2450, 3, 0, 6, false }, { 306, 2450, 2, 0, 6, false }, { 408, 2450, 1, 0, 6, false },
	{ 508, 3050, 1, 3, 8, false },	/* LX 305 */
	{ 575, 3450, 1, 5, 10, false },	/* LX 246: forwarding depends on LX */
	{ 608, 3650, 1, 4, 11, false },	/* LX 304: recommended maximum */
	{ 658, 3950, 1, 6, 12, false },	/* LX 247: forwarding depends on LX */
	{ 612, 2450, 0, 0, 6, true },	/* wedges CPU-port DMA in forwarding (#148) */
};

#define PLL_E214	0xbb00e214
#define SPI_SFCR	RTL9300_SFCR
/* SPI = NOR / 2(D + 1), D = SFCR 31:29; NOR = sw vco / 2(code + 2), code = e220 16:13 (docs/CLOCKS.md).
 * Stock: D 2, code of the swc_pts row (VCO 2450: 25.5 MHz). Fast: D 0, lowest code with SPI <= 122.5 MHz
 * (rated 133; 153.1 corrupts the window; Linux reads clean with 300-59, docs/SPI-LINUX.md, #50, #61). */
#define SPI_D_STOCK	2
#define SPI_FAST_KHZ	122500
#define SPI_WIN		0xb4000000	/* flash window, KSEG1 */
#define SPI_CHK_WORDS	(32 * 1024)	/* 128 KiB per probe region */
#define SWC_LOCK_US	1000	/* SW PLL ready after the relock; unmeasured for VCO steps; expiry = revert */

struct swc_plan {
	u32 e214, e220;
};

static int swc_find(u32 mhz)
{
	int i;

	for (i = 0; i < ARRAY_SIZE(swc_pts); i++)
		if (swc_pts[i].mhz == mhz)
			return i;
	return -1;
}

/* live VCO + e220[8:5] -> nominal MHz of the table, 0 = not a table point */
static u32 swc_live(void)
{
	struct otto_clocks c;
	u32 code = F(R(PLL_E220), 8, 5), khz;
	int i;

	otto_clocks_read(&c);
	khz = c.sw_vco_khz / (2 * (code + 2));
	for (i = 0; i < ARRAY_SIZE(swc_pts); i++)
		if (swc_pts[i].mhz == khz / 1000 && swc_pts[i].code == code)
			return swc_pts[i].mhz;
	return 0;
}

/* register words for point i, or why not: LX within 1 % of an lx_pts rate, SPI <= stock at stock D */
static const char *swc_plan(int i, u32 lx_want, struct swc_plan *pl)
{
	u32 vco = swc_pts[i].vco * 1000, lx = swc_pts[i].lx, best = ~0U, d, k, ok = 0;
	u32 lx_khz, spi_khz;
	struct otto_clocks c;

	otto_clocks_read(&c);
	pl->e214 = R(PLL_E214);
	pl->e220 = (R(PLL_E220) & ~GENMASK(8, 5)) | swc_pts[i].code << 5;
	if (c.sw_vco_khz == vco)
		return NULL;	/* same VCO: only the switch-core divider moves */
	if (lx_want && lx && abs((int)(vco / (2 * (lx + 2)) - lx_want * 1000)) * 100 > lx_want * 1000)
		return "LX of this point is not the requested lx";
	if (!lx) {
		lx_want = lx_want ?: c.lx_khz / 1000;
		for (k = 2; k <= 5; k++) {
			d = abs((int)(vco / (2 * (k + 2)) - lx_want * 1000));
			if (d < best)
				best = d, lx = k;
		}
	}
	lx_khz = vco / (2 * (lx + 2));
	for (k = 2; k <= 5; k++)
		ok |= abs((int)(lx_khz - lx_pts[k] * 1000)) * 100 <= lx_pts[k] * 1000;
	if (!ok)
		return "LX would leave the allowed set (175 204 245 306 +-1 %)";
	spi_khz = vco / (2 * (swc_pts[i].nor + 2)) / (2 * (SPI_D_STOCK + 1));	/* swc_set runs at stock D */
	if (spi_khz > 25521)
		return "NOR/SPI clock would exceed stock 25.5 MHz";
	pl->e214 = (pl->e214 & ~GENMASK(11, 4)) | (swc_pts[i].vco / 50 - 2) << 4;
	pl->e220 = (pl->e220 & ~(GENMASK(16, 13) | GENMASK(12, 9))) | swc_pts[i].nor << 13 | lx << 9;
	return NULL;
}

/* e220 (new LX/NOR codes) then e214 (acts at once), e200 bit 30 relock, console follows LX */
static int swc_write(u32 e220, u32 e214)
{
	u32 e200 = R(PLL_E200) & ~BIT(30);
	ulong t0;

	uart_drain();
	__raw_writel(e220, (void __iomem *)PLL_E220);
	if (e214 != R(PLL_E214))
		__raw_writel(e214, (void __iomem *)PLL_E214);
	__raw_writel(e200, (void __iomem *)PLL_E200);
	__raw_writel(e200 | BIT(30), (void __iomem *)PLL_E200);
	__asm__ __volatile__("sync");
	t0 = timer_get_us();
	while (!(R(PLL_E200) & BIT(16)) && timer_get_us() - t0 < SWC_LOCK_US)
		;
	uart_follow();
	return F(R(PLL_E220), 16, 5) == F(e220, 16, 5) && F(R(PLL_E214), 11, 4) == F(e214, 11, 4) &&
	       (R(PLL_E200) & BIT(16)) ? 0 : -EIO;
}

static bool spi_is_fast(void)
{
	return F(R(SPI_SFCR), 31, 29) < SPI_D_STOCK;
}

/* NOR code for this VCO, ~0 = VCO not in swc_pts (stock) */
static u32 spi_code(u32 vco_khz, bool fast)
{
	int i;

	if (fast)	/* SPI = vco / (4 (code + 2)) <= SPI_FAST_KHZ */
		return max(DIV_ROUND_UP(vco_khz, 4 * SPI_FAST_KHZ), 5U) - 2;
	for (i = 0; i < ARRAY_SIZE(swc_pts); i++)
		if (swc_pts[i].vco * 1000 == vco_khz)
			return swc_pts[i].nor;
	return ~0U;
}

/* order-sensitive sample of the window: two 128 KiB regions (kernel slot a, mid chip), word reads */
static u32 spi_sample(void)
{
	static const ulong base[] = { SPI_WIN + 0x300000, SPI_WIN + 0x1000000 };
	u32 h = 0, i, k;

	for (k = 0; k < ARRAY_SIZE(base); k++)
		for (i = 0; i < SPI_CHK_WORDS; i++)
			h = (h << 5 | h >> 27) ^ __raw_readl((void __iomem *)(base[k] + 4 * i));
	return h;
}

/* SPI to the stock or the fast clock; slower first when lowering. Fast is read back against a sample
 * taken at stock: any difference -> stock again, -EIO (the boot goes on at 25.5 MHz) */
static int spi_set(bool fast)
{
	struct otto_clocks c;
	u32 sfcr = R(SPI_SFCR), code, ref = 0;

	otto_clocks_read(&c);
	code = spi_code(c.sw_vco_khz, fast);
	if (code == ~0U) {
		printf("clocks: spi: VCO %u kHz not in the table, SPI unchanged\n", c.sw_vco_khz);
		return -EINVAL;
	}
	if (fast == spi_is_fast() && code == F(R(PLL_E220), 16, 13))
		return 0;
	if (fast)
		ref = spi_sample();
	if (!fast)
		__raw_writel((sfcr & 0x1fffffff) | SPI_D_STOCK << 29, (void __iomem *)SPI_SFCR);
	__raw_writel((R(PLL_E220) & ~GENMASK(16, 13)) | code << 13, (void __iomem *)PLL_E220);
	if (fast)
		__raw_writel((sfcr & 0x1fffffff), (void __iomem *)SPI_SFCR);
	__asm__ __volatile__("sync");
	if (fast && spi_sample() != ref) {
		puts("clocks: spi: flash window differs at the fast clock, back to stock\n");
		spi_set(false);
		return -EIO;
	}
	return 0;
}

static int swc_set_raw(u32 mhz, bool xp, u32 lx_want)
{
	u32 o214 = R(PLL_E214), o220 = R(PLL_E220);
	struct swc_plan pl;
	struct otto_clocks c;
	const char *why;
	int i = swc_find(mhz);

	if (i < 0 || (swc_pts[i].xp && !xp)) {
		printf("clocks: swcore %u MHz %s\n", mhz, i < 0 ? "not in the table" : "is experimental: needs xp");
		return CMD_RET_FAILURE;
	}
	why = swc_plan(i, lx_want, &pl);
	if (why) {
		printf("clocks: swcore %u MHz refused: %s\n", mhz, why);
		return CMD_RET_FAILURE;
	}
	if (pl.e214 == o214 && pl.e220 == o220)
		return 0;
	if (swc_write(pl.e220, pl.e214)) {
		swc_write(o220, o214);
		puts("clocks: swcore read-back mismatch, old e220/e214 restored\n");
		return CMD_RET_FAILURE;
	}
	otto_clocks_read(&c);
	printf("clocks: swcore now %u kHz (code %u, vco %u), e220 %08x e214 %08x\n",
	       c.sw_vco_khz / (2 * (swc_pts[i].code + 2)), swc_pts[i].code, swc_pts[i].vco, R(PLL_E220), R(PLL_E214));
	return 0;
}

/* the NOR code is re-coded with the VCO: SPI at stock D meanwhile, fast again after */
static int swc_set(u32 mhz, bool xp, u32 lx_want)
{
	bool fast = spi_is_fast();
	int ret;

	if (fast)
		spi_set(false);
	ret = swc_set_raw(mhz, xp, lx_want);
	if (fast)
		spi_set(true);
	return ret;
}

/*
 * MEM bins: PLL rows = Realtek SDK cg_mem.c (same as the stock SPL table); DTR0/1 + DTR2 base =
 * stock SPL DTR table. 650: no PLL row anywhere -> 600 row with NCODE 50 (SPEC).
 * 675-800: `scripts/clock_calc.py ddr-bin` (DRAM datasheet + SDK formulas; 600 PLL row, SPEC).
 */
static const struct mem_bin {
	u16 mhz;
	u32 mpcr[4], dtr0, dtr1, dtr2;
} mem_bins[] = {
	{ 800, { 0x0000007f, 0x400001ef, 0x26a33860, 0x3e0f0000 }, 0xbb755b3a, 0x0b0b051f, 0x0001b000 },
	{ 775, { 0x0000007f, 0x400001ef, 0x26a33860, 0x3c0f0000 }, 0xbb755a3a, 0x0a0a051e, 0x0001a000 },
	{ 750, { 0x0000007f, 0x400001ef, 0x26a33860, 0x3a0f0000 }, 0xbb755a3a, 0x0a0a051d, 0x00019000 },
	{ 725, { 0x0000007f, 0x400001ef, 0x26a33860, 0x380f0000 }, 0xbb755a3a, 0x0a0a051c, 0x00018000 },
	{ 700, { 0x0000007f, 0x400001ef, 0x26a33860, 0x360f0000 }, 0xbb75593a, 0x0909051b, 0x00017000 },
	{ 675, { 0x0000007f, 0x400001ef, 0x26a33860, 0x340f0000 }, 0xbb75593a, 0x0909051a, 0x00016000 },
	/* 662 = 662.5 MHz (NCODE 51); 625 (NCODE 48): sweep points between bins with the 650 DTRs
	 * (CL 10 / CWL 7 valid for tCK 1.5-1.875 ns); experiment only (#101) */
	{ 662, { 0x0000007f, 0x400001ef, 0x26a33860, 0x330f0000 }, 0x99655838, 0x0909061f, 0x00019000 },
	{ 650, { 0x0000007f, 0x400001ef, 0x26a33860, 0x320f0000 }, 0x99655838, 0x0909061f, 0x00019000 },
	{ 625, { 0x0000007f, 0x400001ef, 0x26a33860, 0x300f0000 }, 0x99655838, 0x0909061f, 0x00019000 },
	{ 600, { 0x0000007f, 0x400001ef, 0x26a33860, 0x2e0f0000 }, 0x99644838, 0x0808061f, 0x00016000 },
	{ 550, { 0x000c607f, 0x4000018f, 0x26a33840, 0x2a0f0000 }, 0x98644738, 0x0808051e, 0x00014000 },
	{ 500, { 0x000c607f, 0x4000018f, 0x26a23740, 0x260f0000 }, 0x77533d26, 0x0707031b, 0x00013000 },
	{ 450, { 0x0008407f, 0x4000018f, 0x26a23720, 0x220f0000 }, 0x67533d26, 0x07070418, 0x00011000 },
	{ 400, { 0x0000007f, 0x400001ef, 0x26622520, 0x1e0f0000 }, 0x56433b25, 0x05050315, 0x0000f000 },
	{ 350, { 0x0008407f, 0x4000018f, 0x26222520, 0x1a0f0000 }, 0x55422925, 0x05050312, 0x0000d000 },
	{ 300, { 0x0008407f, 0x4000018f, 0x26222520, 0x160f0000 }, 0x55422825, 0x05050210, 0x0000b000 },
};

#define CANARY_WORDS	1024

/* write back + invalidate every D-cache line (index op over KSEG0, Config1 geometry) */
static void dcache_wbinv_all(void)
{
	u32 c1 = read_c0_config1(), dl = (c1 >> 10) & 7;
	ulong a, line = 2 << dl, end = KSEG0 + line * (64 << ((c1 >> 13) & 7)) * (((c1 >> 7) & 7) + 1);

	if (!dl)
		return;
	for (a = KSEG0; a < end; a += line)
		__asm__ __volatile__("cache 0x01, 0(%0)" : : "r"(a));
	__asm__ __volatile__("sync");
}

static void dp_set(u32 off, u32 v)
{
	__raw_writel(v, (void __iomem *)(SRAM_PARAM + off));
}

static u32 dp_get(u32 off)
{
	return R(SRAM_PARAM + off);
}

/* `clocks set mem` request: bin + experiment overrides (docs/CLOCKS.md (b), #48 #49 #56) */
struct mem_req {
	u32 mhz, method, probe, cl11, dll, dtr0, mpcr_set, mpcr[3], nreg, reg[DS_REG_MAX][2];
};

/* PHY registers an override may touch: DIDER + DDPDR0/1, DACCR .. DWDQSOR */
static bool phy_reg_ok(u32 a)
{
	return !(a & 3) && ((a >= 0xb8001050 && a <= 0xb8001058) || (a >= 0xb8001500 && a <= 0xb80015c4) || a == 0xb8000388);
}

static void put_set(u32 base, const u32 *mpcr, u32 d0, u32 d1, u32 d2, u32 flags, u32 mhz,
		    const struct mem_req *q, bool old)
{
	u32 mr0 = 0, mr2 = 0;
	int i;

	dp_set(base + DS_NREG, q->nreg);	/* old set: the values read now = revert */
	for (i = 0; i < q->nreg; i++) {
		dp_set(base + DS_REG + 8 * i, q->reg[i][0]);
		dp_set(base + DS_REG + 8 * i + 4, old ? R(q->reg[i][0]) : q->reg[i][1]);
	}
	dram_mrs(d0, &mr0, &mr2);	/* checked by the caller when DSF_MRS is set */
	for (i = 0; i < 4; i++)
		dp_set(base + DS_MPCR0 + 4 * i, mpcr[i]);
	dp_set(base + DS_DTR0, d0);
	dp_set(base + DS_DTR1, d1);
	dp_set(base + DS_DTR2, d2);
	dp_set(base + DS_FLAGS, flags);
	dp_set(base + DS_MR0, mr0);
	dp_set(base + DS_MR2, mr2);
	dp_set(base + DS_DLLK_US, DIV_ROUND_UP(512 * 125, max(mhz, 1U) * 100));	/* tDLLK x 1.25 */
}

/* docs/CLOCKS.md (b): DDR3 self-refresh, MEM PLL, DTRs, from SRAM; DRAM contents kept */
/* CL 11 / CWL 8 / WR 12 fields of the 675-800 bins: DTR0 CL 31:28, tWR 27:24, CWL 23:20, CAS_PHY 3:0 */
#define DTR0_CLW_MASK	0xfff0000f
#define DTR0_CL11	0xbb70000a

static int mem_set(const struct mem_req *q)
{
	static const u16 trfc_ns[] = { 90, 110, 160, 260, 350 };	/* 512 Mbit .. 8 Gbit die */
	const struct mem_bin *b = NULL;
	struct otto_clocks c;
	struct sram_win w;
	u32 (*fn)(u32);
	u32 old_mpcr[4], d0 = R(0xb8001008), d1 = R(0xb800100c), d2 = R(0xb8001010);
	u32 dcr = R(0xb8001004), cur, die, dtr2, up, st, i, seed, bad = 0, *buf, *can;
	u32 mr0, mr2, omr0, omr2, flags, mhz = q->mhz, method = q->method, ndtr0, mpcr[4], rev;
	ulong t0;

	for (i = 0; i < ARRAY_SIZE(mem_bins); i++)
		if (mem_bins[i].mhz == mhz)
			b = &mem_bins[i];
	if (!b) {
		/* above 800: CL 13 / CWL 9 are outside the SPL/SDK MR tables and the SoC's 800 MHz rating */
		printf("clocks: no bin for %u MHz (800 775 750 725 700 675 662 650 625 600 550 500 450 400 350 300)\n",
		       mhz);
		return CMD_RET_FAILURE;
	}
	ndtr0 = q->dtr0 ? q->dtr0 : q->cl11 ? (b->dtr0 & ~DTR0_CLW_MASK) | DTR0_CL11 : b->dtr0;
	memcpy(mpcr, b->mpcr, sizeof(mpcr));
	if (q->mpcr_set)
		memcpy(mpcr, q->mpcr, sizeof(q->mpcr));	/* MPCR0-2; NCODE (MPCR3) from the bin */
	/* DRAM CL/CWL/WR (MR0/MR2) change -> MRS + DLL reset in the routine; refresh-off method only */
	if (dram_mrs(ndtr0, &mr0, &mr2) || dram_mrs(d0, &omr0, &omr2)) {
		printf("clocks: DTR0 %08x / live %08x outside the SPL MR table\n", ndtr0, d0);
		return CMD_RET_FAILURE;
	}
	flags = (mr0 != omr0 || mr2 != omr2) ? DSF_MRS : 0;
	if (q->dll)	/* SDK DLL sequence + ZQCL on every change, both directions (#48 lead a) */
		flags = DSF_MRS | DSF_DLLZQ;
	if (flags && !method) {
		printf("clocks: %u MHz changes MR0/MR2 (MRS): nosr method only\n", mhz);
		return CMD_RET_FAILURE;
	}
	/* one x16 die: size bits as in `clocks`; tRFC by die size (SPL rule, docs/CLOCKS.md) */
	die = (F(dcr, 29, 28) + 1) + F(dcr, 25, 24) + (F(dcr, 23, 20) + 11) + (F(dcr, 19, 16) + 8) +
	      3 - 20;	/* log2 Mbit */
	if (F(dcr, 25, 24) != 1 || die < 9 || die > 13) {
		printf("clocks: DCR %08x is not one x16 die of 512 Mbit..8 Gbit\n", dcr);
		return CMD_RET_FAILURE;
	}
	if (mhz * trfc_ns[die - 9] / 1000 + 5 > 255) {	/* DTR2 tRFC 27:20 */
		printf("clocks: tRFC for %u MHz does not fit DTR2\n", mhz);
		return CMD_RET_FAILURE;
	}
	dtr2 = ((mhz * trfc_ns[die - 9] / 1000 + 5) << 20) | b->dtr2;
	otto_clocks_read(&c);
	cur = c.mem_khz / 1000;
	/* CMU_BC_OC0 / CMU_BC_LX* se_dram = (OCP0 = CPU/2 resp. LX <= MEM) (SDK cg_mem.c): must not change, not written */
	if ((c.cpu_khz / 2000 > cur) != (c.cpu_khz / 2000 > mhz) ||	/* OCP0 = CPU/2 (SDK) */
	    (c.lx_khz / 1000 > cur) != (c.lx_khz / 1000 > mhz)) {
		puts("clocks: MEM would cross the CPU or LX clock (SE_DRAM bits): not supported\n");
		return CMD_RET_FAILURE;
	}
	if (otto_ddr_sram_end - otto_ddr_sram > SRAM_CODE_MAX)
		return CMD_RET_FAILURE;
	buf = malloc(2 * CANARY_WORDS * 4 + 32);	/* canary + write-test area */
	if (!buf)
		return CMD_RET_FAILURE;
	can = PTR_ALIGN(buf, 32);
	flush_dcache_range((ulong)can, (ulong)(can + 2 * CANARY_WORDS));
	can = (u32 *)CKSEG1ADDR(can);
	seed = 0x5aa5c33c ^ (u32)timer_get_us();
	for (i = 0; i < CANARY_WORDS; i++)
		can[i] = (4 * i) ^ seed;
	for (i = 0; i < 4; i++)
		old_mpcr[i] = R(0xb8000234 + 4 * i);
	up = mhz > cur;

	printf("clocks: mem %u -> %u MHz, %s; DTR %s the clock change\n", cur, mhz,
	       method ? "refresh off (DMCR bit 24)" : "self-refresh (MPMR0 PM_MODE 2, SPEC)",
	       flags ? "after (refresh still off)" : up ? "before" : "after");
	if (flags)
		printf("clocks: MRS after the PLL: DMCR MR2 %08x -> %08x, MR0 %08x -> %08x + DLL reset "
		       "(0x100), %u us tDLLK, MR3 %08x; same back on revert\n", omr2, mr2, omr0, mr0,
		       DIV_ROUND_UP(512 * 125, mhz * 100), DMCR_MR(3));
	printf("clocks: write 0xb8001008 DTR0 %08x -> %08x%s\n", d0, ndtr0,
	       q->dtr0 ? " (override)" : q->cl11 ? " (cl11)" : "");
	printf("clocks: write 0xb800100c DTR1 %08x -> %08x\n", d1, b->dtr1);
	printf("clocks: write 0xb8001010 DTR2 %08x -> %08x\n", d2, dtr2);
	printf("clocks: write 0xb800101c DMCR %08x (rewrite: DTR latch), poll bit 31\n", R(0xb800101c));
	if (method)
		puts("clocks: write 0xb800101c DMCR bit 24 = 1 (refresh off), = 0 after the PLL\n");
	else
		printf("clocks: write 0xb8001040 MPMR0 %08x PM_MODE 29:28 = 2, = 0 after the PLL\n",
		       R(0xb8001040));
	printf("clocks: write 0xb8000244 MPCR4 %08x clk_oe 5:0 = 0, 200 us\n", R(0xb8000244));
	for (i = 0; i < 4; i++)
		printf("clocks: write 0x%08x MPCR%u %08x -> %08x%s\n", 0xb8000234 + 4 * i, i,
		       old_mpcr[i], mpcr[i], q->mpcr_set && i < 3 ? " (override)" :
		       mhz >= 650 ? " (SPEC)" : "");
	printf("clocks: write 0xb8000248/24c MPCR5/6 %08x %08x -> 0\n", R(0xb8000248), R(0xb800024c));
	for (i = 0; i < q->nreg; i++)
		printf("clocks: write 0x%08x %08x -> %08x (override, clk_oe = 0)\n", q->reg[i][0],
		       R(q->reg[i][0]), q->reg[i][1]);
	puts("clocks: 5 us, clk_oe = 0x3f, 200 us\n");
	printf("clocks: write 0xb8001500 DACCR %08x bit 4 0 -> 1, bit 5 = 1 (PHY FIFO pointer clear)\n",
	       R(0xb8001500));
	printf("clocks: canary %u words at %p, revert to the current set on mismatch%s\n",
	       CANARY_WORDS, can, q->probe ? " and after it (probe)" : "");

	fn = sram_load(&w, otto_ddr_sram, otto_ddr_sram_end);
	put_set(DP_NEW, mpcr, ndtr0, b->dtr1, dtr2, flags ?: up ? DSF_DTR_FIRST : 0, mhz, q, false);
	put_set(DP_OLD, old_mpcr, d0, d1, d2, flags ?: up ? 0 : DSF_DTR_FIRST, cur, q, true);
	dp_set(DP_METHOD, method);
	dp_set(DP_LOOPS_US, DIV_ROUND_UP(c.cpu_khz, 2000));	/* 2 cycles per loop */
	dp_set(DP_CAN_ADDR, (u32)(ulong)can);
	dp_set(DP_CAN_WORDS, CANARY_WORDS);
	dp_set(DP_CAN_SEED, seed);
	for (i = DP_STATUS; i < DP_SAVE; i += 4)
		dp_set(i, 0);
	dp_set(DP_WR_BAD, 0);
	dp_set(DP_WR_XOR, 0);
	dp_set(DP_PROBE, q->probe);
	if (read_c0_status() & ST0_IE) {	/* U-Boot runs with interrupts off; a handler would run from DRAM */
		puts("clocks: CP0 Status.IE = 1, refused\n");
		sram_unload(&w);
		free(buf);
		return CMD_RET_FAILURE;
	}
	if (IS_ENABLED(CONFIG_NETDEVICES))
		rtl930x_eth_quiesce();	/* no NIC DMA into DRAM during the change (#101) */
	uart_drain();
	t0 = timer_get_us();
	dcache_wbinv_all();	/* last: no dirty line may be evicted into a DRAM in self-refresh */
	st = fn(SRAM_PARAM);
	t0 = timer_get_us() - t0;
	printf("\nclocks: routine %lu us, status 0x%02x, DMCR polls left %u, MPMR0 in SR %08x exit %08x\n",
	       t0, st, dp_get(DP_DMCR_POLLS), dp_get(DP_MPMR0_SR), dp_get(DP_MPMR0_EXIT));
	/* one parseable line per attempt (scripts/mem_tap_sweep.py) */
	if (st & (DST_CANARY | DST_PROBE))
		printf("clocks: write test %u bad at the new clock, xor %08x\n", dp_get(DP_WR_BAD),
		       dp_get(DP_WR_XOR));
	if (st & (DST_CANARY | DST_PROBE))
		printf("clocks: canary %u bad at the new clock (%u in the burst pass), xor %08x, first +0x%x = "
		       "%08x want %08x, revert code %u\n", dp_get(DP_CAN_BAD), dp_get(DP_CAN_BURST),
		       dp_get(DP_CAN_XOR), dp_get(DP_CAN_OFF), dp_get(DP_CAN_VAL), dp_get(DP_CAN_OFF) ^ seed,
		       dp_get(DP_REV_CODE));
	rev = dp_get(DP_REV_CODE);
	sram_unload(&w);
	for (i = 0; i < CANARY_WORDS; i++)
		bad += can[i] != ((4 * i) ^ seed);
	free(buf);
	otto_clocks_read(&c);
	printf("clocks: mem now %u kHz, DTR0 %08x DTR1 %08x DTR2 %08x, canary %u bad\n", c.mem_khz,
	       R(0xb8001008), R(0xb800100c), R(0xb8001010), bad);
	if (q->probe) {
		/* probe passes when it is back on the old set with good data; the result is the count */
		st = (st & ~(DST_CANARY | DST_PROBE | DST_REV_OK)) | rev;
		printf("clocks: probe %s\n", st || bad ? "FAIL (not back cleanly)" : "OK");
		return st || bad ? CMD_RET_FAILURE : 0;
	}
	if (st || bad) {
		printf("clocks: mem set FAIL (%s)\n",
		       (st & DST_CODE) == DST_BUSY ? "controller busy, nothing changed" :
		       (st & DST_CODE) == DST_DTR_PRE ? "DTR latch timeout, clock unchanged" :
		       (st & DST_CODE) == DST_REFRESH ? "refresh toggle timeout" :
		       (st & DST_CODE) == DST_DTR_POST ? "DTR latch timeout after the change" :
		       (st & DST_CODE) == DST_MRS ? "DTR latch / MRS timeout after the change" :
		       st & DST_REV_OK ? "data bad at the new clock, reverted" :
		       st & DST_REV_BAD ? "data bad, revert did not help" : "canary bad");
		return CMD_RET_FAILURE;
	}
	puts("clocks: mem set OK\n");
	return 0;
}

/* `clocks fast` = CPU 1000 MHz (/3), DDR, SPI 122.5 MHz (Linux needs 300-59 for it, #50) */
#define FAST_E208	0x3a8
#define FAST_E210	0x6b439e13

/* DRAM controller prefetch, MCR 23 ip_ref / 22 dp_ref; Realtek enables with 0 then 1 (#52) */
#define MCR_REG		RTL9300_MCR
#define MCR_PREF	(BIT(23) | BIT(22))

#define FAST_MEM_MHZ	650	/* runtime change with refresh paused (nosr); self-refresh mode hangs (#39) */
#define DTR0_REG	RTL9300_DTR0
#define DMCR_REG	RTL9300_DMCR
#define DACCR_REG	RTL9300_DACCR
/* tREFI = (t + 1) << (unit + 5) clk: t 8, unit 4 = 4608 clk = 7.09 us at 650 MHz (stock unit 3) */
#define DTR0_REFI	((8 << 8) | (4 << 4))

static int refi_set(void)
{
	u32 i;

	__raw_writel((R(DTR0_REG) & ~0xff0) | DTR0_REFI, (void __iomem *)DTR0_REG);
	__raw_writel(R(DMCR_REG), (void __iomem *)DMCR_REG);	/* rewrite = latch DTRs (SDK) */
	udelay(1);	/* SDK: >= 10 MEM clocks before the busy bit is valid (17 ns at 600 MHz) */
	for (i = 0; i < 64 && (R(DMCR_REG) & BIT(31)); i++)	/* latch ~1 us; 64 polls >= 3.2 us */
		;
	if (R(DMCR_REG) & BIT(31)) {
		puts("clocks: DTR latch still busy after 64 polls\n");
		return CMD_RET_FAILURE;
	}
	/* SDK after every DTR latch: DACCR ac_bptr_clear 0 -> 1 (PHY read FIFO pointer reset) */
	__raw_writel(R(DACCR_REG) & ~BIT(4), (void __iomem *)DACCR_REG);
	__raw_writel(R(DACCR_REG) | BIT(4), (void __iomem *)DACCR_REG);
	__asm__ __volatile__("sync");
	return 0;
}

/* CPU MHz -> NCODE (e208 11:4) + DIVN2 code (e210 6:4): 800 = stock /4 (VCO 3200); 1000, 1050 /3;
 * 1100-1425 step 25 /2 (VCO 2200-2850). 1450 and 1500 hung in the survey (docs/OVERCLOCK.md) */
static int cpu_code(u32 mhz, u32 *ncode, u32 *div)
{
	if (mhz == 800)
		*div = 2;
	else if (mhz == 1000 || mhz == 1050)
		*div = 1;
	else if (mhz >= 1100 && mhz <= 1425 && !(mhz % 25))
		*div = 0;
	else
		return -EINVAL;
	*ncode = mhz * (*div + 2) / 50 - 2;
	return 0;
}

static u32 sram_live(void)
{
	return R(0xb8000700) & BIT(1) ? 500 : 250;	/* PLL_SRAM_CTRL sram_pll_sel */
}

void otto_turbo_live(struct otto_turbo *t)
{
	struct otto_clocks c;

	otto_clocks_read(&c);
	t->cpu = c.cpu_khz / 1000;
	t->ddr = c.mem_khz / 1000;
	t->lx = c.lx_khz / 1000;
	t->sram = sram_live();
	t->swcore = swc_live();
	t->spi = spi_is_fast() ? 122 : 25;
}

/* Profile check without touching hardware: NULL = every value is supported; 0 = keep */
const char *otto_turbo_check(const struct otto_turbo *t)
{
	struct otto_turbo l;
	u32 i, ok, n, d;

	otto_turbo_live(&l);
	if (t->cpu && t->cpu != l.cpu && cpu_code(t->cpu, &n, &d))
		return "cpu: 800 1000 1050, or 1100-1425 in steps of 25";
	for (i = 0, ok = !t->ddr || t->ddr == l.ddr; i < ARRAY_SIZE(mem_bins); i++)
		ok |= mem_bins[i].mhz == t->ddr;
	if (!ok)
		return "ddr: no bin (`clocks set mem` list)";
	for (i = 2, ok = !t->lx || t->lx == l.lx; i <= 5; i++)
		ok |= lx_pts[i] == t->lx;
	if (!ok)
		return "lx: 175 204 245 306 only";
	if (t->sram && t->sram != 250 && t->sram != 500)
		return "sram: 250 or 500";
	if (t->spi && t->spi != 25 && t->spi != 122)
		return "spi: 25 (stock 25.5 MHz) or 122 (122.5 MHz)";
	if (t->swcore && t->swcore != l.swcore) {
		struct swc_plan pl;
		const char *why;

		i = swc_find(t->swcore);
		if (i < 0)
			return "swcore: 245 306 408 508 575 608 658 (612 experimental)";
		if (swc_pts[i].xp && !t->swcore_xp)
			return "swcore: this value is experimental, needs swcore_xp=1";
		why = swc_plan(i, t->lx, &pl);
		if (why)
			return why;
	}
	return NULL;
}

#define CMUCR_OC0	RTL9300_CMU_BC_OC0	/* SE_DRAM bit 9 = MEM >= OCP0 (CPU/2), docs/OVERCLOCK.md; stock 1, a constant in the SDK */

/* #160: SE_DRAM through the DDR routine's register override: written while clk_oe = 0 and the DRAM is not accessed (the SDK
 * writes it in cg_mem_pll_init); a plain SRAM-routine write hung both in Linux and here. MEM re-set at its live bin. */
static int sedram_set(u32 want)
{
	u32 cur = R(CMUCR_OC0), val = want ? cur | BIT(9) : cur & ~BIT(9);
	struct mem_req q = { .method = 1, .nreg = 1 };
	struct otto_clocks c;
	int ret;

	if (val == cur) {
		printf("clocks: CMUCR_OC0 SE_DRAM already %u (%08x)\n", want, cur);
		return 0;
	}
	otto_clocks_read(&c);
	q.mhz = c.mem_khz / 1000;
	q.reg[0][0] = CMUCR_OC0;
	q.reg[0][1] = val;
	ret = mem_set(&q);
	printf("clocks: CMUCR_OC0 SE_DRAM %u: %08x -> %08x (%s)\n", want, cur, R(CMUCR_OC0), ret ? "FAIL" : "ok");
	return ret;
}

/* CPU (+ SRAM select, applied by the same re-lock); no lock -> re-lock at the previous values */
static int turbo_cpu(u32 mhz, u32 sram)
{
	u32 e208 = R(0xbb00e208), e210 = R(0xbb00e210), n = F(e208, 11, 4), d = F(e210, 6, 4);
	int ret;

	if (mhz)
		cpu_code(mhz, &n, &d);	/* checked by otto_turbo_check */
	sram_req = sram ? sram == 500 : -1;
	ret = cpu_set((e208 & ~GENMASK(11, 4)) | n << 4, (e210 & ~GENMASK(6, 4)) | d << 4, 0);
	sram_req = -1;
	if (ret && !cpu_set(e208, e210, 0))
		puts("clocks: CPU back on its PLL at the previous rate\n");
	return ret;
}

static int turbo_ddr(u32 mhz)
{
	struct mem_req q = { .mhz = mhz, .method = 1 };
	int ret = mem_set(&q);	/* reverts by itself on a bad canary */

	/* tREFI 4608 clk <= 7.8 us needs DDR >= 591 MHz; stock 600 keeps its bin tREFI */
	if (!ret && mhz > 600)
		ret = refi_set();
	return ret;
}

static int turbo_apply(const struct otto_turbo *t, const struct otto_turbo *l)
{
	bool cpu = t->cpu && t->cpu != l->cpu, sram = t->sram && t->sram != l->sram;
	bool ddr = t->ddr && t->ddr != l->ddr;
	struct otto_clocks cl;
	int ret = 0;
	u32 i;

	/* #101: the DDR change at CPU 1000 hung 3-4 in 20 power-ups, at CPU 800 0 in 45 -> DDR at the
	 * lower CPU rate: raising = DDR first, CPU last; lowering = CPU first */
	if (cpu && t->cpu < l->cpu)
		ret = turbo_cpu(t->cpu, 0);
	else if (ddr)
		ret = turbo_ddr(t->ddr);
	if (ret)
		return ret;
	if (cpu && t->cpu > l->cpu)
		ret = turbo_cpu(t->cpu, 0);
	else if (ddr && cpu && t->cpu < l->cpu)
		ret = turbo_ddr(t->ddr);
	if (ret)
		return ret;
	/* SRAM select last, its own re-lock at the final CPU rate: a CPU and SRAM change in one re-lock
	 * runs at the new CPU rate with the old CPU_SRAM_ASY_TIMING until the routine's write (hung once
	 * at cpu 1400 + sram 500, 2026-10-13); alone, the class is recomputed for the live CPU */
	if (sram)
		ret = turbo_cpu(0, t->sram);
	if (ret)
		return ret;
	if ((cpu && t->cpu > 800) || (ddr && t->ddr > 600)) {	/* DRAM prefetch with an overclock (#52) */
		__raw_writel(R(MCR_REG) & ~MCR_PREF, (void __iomem *)MCR_REG);
		__raw_writel(R(MCR_REG) | MCR_PREF, (void __iomem *)MCR_REG);
	}
	if (t->sedram_set)
		ret = sedram_set(t->sedram);
	if (ret)
		return ret;
	__asm__ __volatile__("sync");
	/* swcore before LX: a VCO point re-codes LX itself (wanted lx = profile lx); never in the SRAM routines */
	if (t->swcore && t->swcore != l->swcore)
		ret = swc_set(t->swcore, true, t->lx);
	otto_clocks_read(&cl);
	for (i = 2; !ret && t->lx && t->lx != cl.lx_khz / 1000 && cl.sw_vco_khz == 2450000 && i <= 5; i++)
		if (lx_pts[i] == t->lx)	/* the console follows */
			ret = lx_set(i);
	/* SPI last, after the VCO settled; a failed check leaves stock SPI and does not fail the profile */
	if (!ret && t->spi && t->spi != l->spi && spi_set(t->spi == 122))
		puts("clocks: SPI stays at 25.5 MHz\n");
	return ret;
}

/*
 * Turbo profile (#46, #105): `turbo`, `clocks turbo`, M3 autoboot. Order per turbo_apply; 0 = keep.
 * Any failure -> back to the clocks it started from (best effort) and print why.
 */
int otto_turbo(const struct otto_turbo *t)
{
	const char *why = otto_turbo_check(t);
	struct otto_turbo l, now;
	int ret;

	if (why) {
		printf("clocks: turbo refused: %s\n", why);
		return CMD_RET_FAILURE;
	}
	otto_turbo_live(&l);
	ret = turbo_apply(t, &l);
	if (ret) {
		otto_turbo_live(&now);
		printf("clocks: turbo FAIL, reverting to cpu %u mem %u lx %u sram %u swcore %u\n", l.cpu, l.ddr, l.lx, l.sram, l.swcore);
		if (turbo_apply(&l, &now))
			puts("clocks: revert FAIL too: clocks as listed below\n");
	}
	otto_turbo_live(&now);
	printf("clocks: turbo %s = cpu %u MHz, mem %u MHz, lx %u MHz, sram %u MHz, swcore %u MHz, MCR %08x, spi %u MHz\n",
	       ret ? "reverted" : "OK", now.cpu, now.ddr, now.lx, now.sram, now.swcore, R(MCR_REG), now.spi == 122 ? 122 : 25);
	return ret;
}

static int fast_set(void)
{
	struct otto_turbo t = { .cpu = 1000, .ddr = FAST_MEM_MHZ, .spi = 122 };
	int ret = otto_turbo(&t);

	if (!ret)
		printf("clocks: fast = cpu 1000 MHz, mem %u MHz, tREFI 4608 clk, dram prefetch on (MCR %08x), "
		       "spi %s\n", FAST_MEM_MHZ, R(MCR_REG), spi_is_fast() ? "122.5 MHz" : "25.5 MHz");
	return ret;
}

#define CLI_REG_MAX	4	/* command line < 240 chars (console) */

/* <MHz> [nosr] [probe] [cl11] [dtr0 <hex>] [mpcr <m0> <m1> <m2>] [dqshift <n>] [reg <a> <v>]... */
static int mem_cmd(int n, char *const v[])
{
	struct mem_req q = { .mhz = dectoul(v[0], NULL) };
	int i, dqs = 0, shift = 0, wdq = 0, wshift = 0;
	const char *wt = NULL;

	for (i = 1; i < n; i++) {
		if (!strcmp(v[i], "nosr")) {
			q.method = 1;
		} else if (!strcmp(v[i], "wtaps") && i + 1 < n && strlen(v[i + 1]) == 32) {
			wt = v[++i];
		} else if (!strcmp(v[i], "wdqshift") && i + 1 < n) {
			wshift = simple_strtol(v[++i], NULL, 10);
			wdq = 1;
		} else if (!strcmp(v[i], "rtaps") && i + 1 < n) {
			i++;	/* applied below */
		} else if (!strcmp(v[i], "dll")) {
			q.dll = 1;
		} else if (!strcmp(v[i], "probe")) {
			q.probe = 1;
		} else if (!strcmp(v[i], "cl11")) {
			q.cl11 = 1;
		} else if (!strcmp(v[i], "dtr0") && i + 1 < n) {
			q.dtr0 = hextoul(v[++i], NULL);
		} else if (!strcmp(v[i], "mpcr") && i + 3 < n) {
			q.mpcr_set = 1;
			q.mpcr[0] = hextoul(v[++i], NULL);
			q.mpcr[1] = hextoul(v[++i], NULL);
			q.mpcr[2] = hextoul(v[++i], NULL);
		} else if (!strcmp(v[i], "dqshift") && i + 1 < n && !dqs) {
			dqs = 1;
			shift = simple_strtol(v[++i], NULL, 10);
		} else if (!strcmp(v[i], "reg") && i + 2 < n && q.nreg < CLI_REG_MAX) {
			q.reg[q.nreg][0] = hextoul(v[++i], NULL);
			q.reg[q.nreg][1] = hextoul(v[++i], NULL);
			if (!phy_reg_ok(q.reg[q.nreg][0])) {
				printf("clocks: reg %08x: PHY overrides only (b8001050..58, b8001500..15c4)\n",
				       q.reg[q.nreg][0]);
				return CMD_RET_FAILURE;
			}
			q.nreg++;
		} else {
			printf("clocks: mem option '%s' unknown or incomplete (max %u reg)\n", v[i],
			       CLI_REG_MAX);
			return CMD_RET_USAGE;
		}
	}
	/* rtaps <64 hex>: read tap (cur_tap 12:8) per DACDQ entry, 0x1510.. (16 RR) then 0x1550.. (16 FR),
	 * two hex digits each, from scripts/ddr_retrain.py (#48 lead d) */
	for (i = 1; i < n; i++)
		if (!strcmp(v[i], "rtaps") && i + 1 < n && strlen(v[i + 1]) == 64 && !dqs) {
			char hx[3] = "";
			int k;

			for (k = 0; k < 32; k++) {
				u32 a = (k < 16 ? 0xb8001510 : 0xb8001550) + 4 * (k % 16);

				memcpy(hx, v[i + 1] + 2 * k, 2);
				q.reg[q.nreg][0] = a;
				q.reg[q.nreg++][1] = (R(a) & ~GENMASK(12, 8)) | (hextoul(hx, NULL) & 31) << 8;
			}
		}
	/* dqshift: every DQ's trained read tap (DACDQ_IDX_RR/FR cur_tap 12:8) + shift, clamped 0..31 */
	for (i = 0; dqs && i < 32; i++) {
		u32 a = (i < 16 ? 0xb8001510 : 0xb8001550) + 4 * (i % 16), r = R(a);
		int t = clamp((int)F(r, 12, 8) + shift, 0, 31);

		q.reg[q.nreg][0] = a;
		q.reg[q.nreg++][1] = (r & ~GENMASK(12, 8)) | t << 8;
	}
	/* wdqshift / wtaps: write DQ taps (DACDQ_IDX_RR phase_shift_90 28:24, 16 RR regs) + shift or set, on any
	 * read-tap entry for the same register (#48 lead d) */
	for (i = 0; (wdq || wt) && i < 16; i++) {
		u32 a = 0xb8001510 + 4 * i, k, r;
		int t;

		for (k = 0; k < q.nreg && q.reg[k][0] != a; k++)
			;
		if (k == q.nreg) {
			if (q.nreg >= DS_REG_MAX)
				return CMD_RET_USAGE;
			q.reg[q.nreg][0] = a;
			q.reg[q.nreg++][1] = R(a);
		}
		r = q.reg[k][1];
		if (wt) {	/* wtaps <32 hex>: write tap per RR register, two hex digits each */
			char hx[3] = { wt[2 * i], wt[2 * i + 1], 0 };

			t = hextoul(hx, NULL) & 31;
		} else {
			t = clamp((int)F(r, 28, 24) + wshift, 0, 31);
		}
		q.reg[k][1] = (r & ~GENMASK(28, 24)) | t << 24;
	}
	return mem_set(&q);
}

/* ns per 32-bit access over 4 KiB: uncached read, uncached write, cached read after a D-cache
 * invalidate (line fills) - on-chip SRAM (free area above the routines) vs DRAM (#103) */
#define BENCH_SRAM	0x1f00c000	/* bus address: SRAM window, 48 KiB above SRAM_RUN code + params */
static int mem_bench(void)
{
	static const char *const what[] = { "uc read", "uc write", "c read (fill)" };
	ulong bus[2];
	u32 *dram = memalign(32, 4096);
	struct sram_win w = { .sram = R(SRAMSAR0), .um = R(UMSAR0) };
	int r, k, i;

	if (!dram)
		return CMD_RET_FAILURE;
	__raw_writel(SRAM_WIN, (void __iomem *)UMSAR0);
	__raw_writel(SRAM_WIN, (void __iomem *)SRAMSAR0);
	__asm__ __volatile__("sync");
	bus[0] = BENCH_SRAM;
	bus[1] = virt_to_phys(dram);
	printf("membench: PLL_SRAM_CTRL %08x, CPU_SRAM_ASY_TIMING %08x, tbclk %lu\n", R(0xb8000700),
	       R(CPU_SRAM_ASY_TIMING), get_tbclk());
	for (r = 0; r < 2; r++) {
		volatile u32 *uc = (u32 *)CKSEG1ADDR(bus[r]), *c = (u32 *)CKSEG0ADDR(bus[r]);
		u64 t;
		u32 sum = 0;

		for (k = 0; k < 3; k++) {
			if (k == 2)
				invalidate_dcache_range((ulong)c, (ulong)c + 4096);
			t = get_ticks();
			for (i = 0; i < 1024; i++) {
				if (k == 0)
					sum += uc[i];
				else if (k == 1)
					uc[i] = i;
				else
					sum += c[i];
			}
			t = get_ticks() - t;
			printf("membench %s %s: %llu ps/access\n", r ? "dram" : "sram", what[k],
			       t * 1000000000000ULL / get_tbclk() / 1024);
		}
		(void)sum;
	}
	__raw_writel(w.sram, (void __iomem *)SRAMSAR0);
	__raw_writel(w.um, (void __iomem *)UMSAR0);
	__asm__ __volatile__("sync");
	free(dram);
	return 0;
}

static int do_clocks(struct cmd_tbl *cmdtp, int flag, int argc, char *const argv[])
{
	struct otto_clocks c;
	u32 e208 = R(0xbb00e208), e210 = R(0xbb00e210), e214 = R(0xbb00e214), e220 = R(0xbb00e220);
	u32 div;

	if (argc == 2 && !strcmp(argv[1], "fast"))
		return fast_set() ? CMD_RET_FAILURE : 0;
	if (argc == 2 && !strcmp(argv[1], "membench"))
		return mem_bench();
	/* clocks set sram 250|500 force: CPU PLL re-locked at its live values with the SRAM select */
	if (argc == 5 && !strcmp(argv[1], "set") && !strcmp(argv[2], "sram") && !strcmp(argv[4], "force")) {
		int ret;

		sram_req = dectoul(argv[3], NULL) == 500;
		ret = cpu_set(R(0xbb00e208), R(0xbb00e210), 0);
		sram_req = -1;
		return ret;
	}
	if (argc > 1) {
		if (argc < 5 || strcmp(argv[1], "set") || strcmp(argv[argc - 1], "force"))
			return CMD_RET_USAGE;
		if (!strcmp(argv[2], "mem"))
			return mem_cmd(argc - 4, argv + 3);
		/* clocks set cpu <e208> <e210> [relock 0|1] force  (values: scripts/clock_calc.py) */
		if ((argc == 5 || argc == 6) && !strcmp(argv[2], "swcore"))
			return swc_set(dectoul(argv[3], NULL), argc == 6 && !strcmp(argv[4], "xp"), 0);
		if (argc == 5 && !strcmp(argv[2], "lx"))
			return lx_set(dectoul(argv[3], NULL));
		if (argc < 6 || strcmp(argv[2], "cpu"))
			return CMD_RET_USAGE;
		return cpu_set(hextoul(argv[3], NULL), hextoul(argv[4], NULL),
			       argc > 6 ? hextoul(argv[5], NULL) : 0);
	}
	otto_clocks_read(&c);
	khz("cpu", c.cpu_khz);
	khz(" (ocp0; vco", c.cpu_vco_khz);
	printf(" = 25 MHz x%s(%u + 2) x 2 / %u, / (%u + 2)); src %s\n",
	       (e208 & BIT(2)) ? "4 x " : "", F(e208, 11, 4), 1 << (e208 & 3), F(e210, 6, 4),
	       c.cpu_on_pll ? "pll" : "ALT (SSR.ckse_ocp0 = 0, rate measured, vco not in use)");
	khz("timer", c.cpu_khz / 2);
	printf(" (CP0 Count = cpu / 2)\n");
	khz("lx", c.lx_khz);
	khz(" (sw vco", c.sw_vco_khz);
	printf(" = 25 MHz x%s(%u + 2) x 2 / %u, / 2(%u + 2))\n", (e214 & BIT(2)) ? "4 x " : "",
	       F(e214, 11, 4), 1 << (e214 & 3), F(e220, 12, 9));
	khz("spi", c.spi_khz);
	khz(" (nor", c.nor_khz);
	printf(" = sw vco / 2(%u + 2), / SFCR %u)\n", F(e220, 16, 13),
	       2 * (F(R(0xb8001200), 31, 29) + 1));
	div = DIV_ROUND_CLOSEST(c.lx_khz * 1000, 16 * gd->baudrate);
	printf("uart %u baud: divisor %u -> %u baud (lx / 16 / divisor)\n", gd->baudrate, div,
	       c.lx_khz * 1000 / (16 * max(div, 1U)));
	khz("mem", c.mem_khz);
	printf(" (DDR%u-%u; 25 MHz x (%u + 2) / 2 / %u)\n", F(R(0xb8001000), 31, 28) + 1,
	       2 * c.mem_khz / 1000, F(R(0xb8000240), 31, 24), 1 << F(R(0xb800023c), 15, 14));
	ddr(c.mem_khz);
	return 0;
}

U_BOOT_CMD(clocks, 24, 0, do_clocks, "show CPU/LX/SPI/MEM clocks and DDR3 timings; set CPU/MEM PLL",
	   "\n  rates decoded from the PLL registers; docs/CLOCKS.md\n"
	   "clocks fast  - CPU 1000 MHz, DDR 650 MHz, tREFI 7.1 us, DRAM controller prefetch, SPI 122.5 MHz\n"
	   "clocks membench - ns per access, on-chip SRAM vs DRAM (#103)\n"
	   "clocks set sram 250|500 force - SRAM clock (PLL_SRAM_CTRL) via a CPU PLL re-lock at the live rate\n"
	   "clocks set cpu <e208> <e210> [relock 0|1] force\n"
	   "  - CPU PLL from SRAM (stock sequence); relock 0 = e200 bit 30 (default), 1 = e220 bit 17\n"
	   "clocks set lx <code 2..5> force  - LX = 2450 / (2 x (code + 2)) MHz; 5 = stock 175\n"
	   "clocks set swcore <245|306|408|508|575|608|658> [xp] force - switch-core clock (e220/e214 + relock); 612 needs xp\n"
	   "clocks set mem <MHz> [nosr] force\n"
	   "  - DDR3 clock to a bin (800..675 step 25: CL 11 CWL 8 via MRS, nosr only; 650 600 550 ...),\n"
	   "    DRAM kept: self-refresh (nosr: refresh off), MEM PLL, DTRs [, MRS + DLL reset], from\n"
	   "    SRAM; reverts if a canary reads back wrong\n"
	   "  experiment options (before force): probe (always revert, report canary), cl11\n"
	   "    (CL 11 / CWL 8 / WR 12 at this clock), dtr0 <hex>, mpcr <m0> <m1> <m2>,\n"
	   "    dqshift <n> (all 32 DQ read taps + n),\n"
	   "    reg <PHY addr> <val> (up to 4; DIDER/DDPDR, DACCR..DWDQSOR; written with clk_oe = 0)");

/* Kernel DTB gets the live rates: OpenWrt rtl930x.dtsi uses fixed clocks + /cpus/frequency */
static void fdt_set_rate(void *blob, const char *path, const char *prop, u32 hz)
{
	int off = fdt_path_offset(blob, path);

	if (off >= 0 && fdt_getprop(blob, off, prop, NULL))
		fdt_setprop_u32(blob, off, prop, hz);
}

int ft_board_setup(void *blob, struct bd_info *bd)
{
	struct otto_clocks c;
	int off;

	otto_clocks_read(&c);
	fdt_set_rate(blob, "/cpus", "frequency", c.cpu_khz * 1000);	/* CP0 timer = this / 2 */
	fdt_set_rate(blob, "/cpu-clock", "clock-frequency", c.cpu_khz * 1000);
	fdt_set_rate(blob, "/lx_clk", "clock-frequency", c.lx_khz * 1000);
	/* mainline DTS fixed clocks: `clock-175mhz` (lx_clk: UART, timer, wdt via `clocks`) = LX,
	 * `clock-800mhz` (baseclk: cpu@0) = CPU; matched by their stock rates */
	fdt_for_each_node_by_compatible(off, blob, -1, "fixed-clock") {
		const fdt32_t *f = fdt_getprop(blob, off, "clock-frequency", NULL);

		if (f && fdt32_to_cpu(*f) == 175000000)
			fdt_setprop_u32(blob, off, "clock-frequency", c.lx_khz * 1000);
		else if (f && fdt32_to_cpu(*f) == 800000000)	/* `clock-800mhz` (baseclk) = cpu@0 clocks */
			fdt_setprop_u32(blob, off, "clock-frequency", c.cpu_khz * 1000);
	}
	fdt_for_each_node_by_compatible(off, blob, -1, "ns16550a")
		if (fdt_getprop(blob, off, "clock-frequency", NULL))
			fdt_setprop_u32(blob, off, "clock-frequency", c.lx_khz * 1000);
	printf("fdt: clocks cpu %u kHz%s, lx %u kHz\n", c.cpu_khz,
	       c.cpu_on_pll ? "" : " (alternate clock, measured)", c.lx_khz);
	return 0;
}
