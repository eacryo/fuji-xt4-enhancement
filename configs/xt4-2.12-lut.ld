/* X-T4 2.12 menu-driven SD-card LUT loader.
 * Main code sits in the free 0x896000..0x897f58 gap (logger metadata ends
 * 0x895f50, eye_window36 starts 0x898000).  The five hook entry points are
 * placed in the separate free 0x89a940..0x89b000 gap because the main text
 * slot is tight.  ABI metadata stays in the same image gap.  The 32 KiB LUT
 * table, 8 KiB read piece, 8 KiB task stack, parser state and the shared menu
 * block live above ffboot in RAM that the stock application-start emulator
 * run left untouched; lut_ensure_started() clears that range (skipping the
 * shared menu block) before first use and the .zerobss metadata names the
 * whole segment exactly.  Only small guard words remain in the ffboot image
 * so the loader provides their initial zero. */
PHDRS { code PT_LOAD FLAGS(5); extra PT_LOAD FLAGS(5); meta PT_LOAD FLAGS(4); guard PT_LOAD FLAGS(6); bss PT_LOAD FLAGS(6); }
SECTIONS {
 .text.lutextra 0x0089A940 : { KEEP(*(.text.lutextra*)) } :extra
 .text 0x00896000 : { *(.text*) *(.rodata*) } :code
 /* Keep the shared card-lock
  * word at 0x00897F78 and the guard words at their original 0x00897F80
  * area; place the 32 bytes of modulemeta/zerobss immediately before the
  * lock. */
 .modulemeta 0x00897F58 : { KEEP(*(.modulemeta*)) } :meta
 .zerobss 0x00897F68 : { KEEP(*(.zerobss)) } :meta
 .bss.cardlock 0x00897F78 (NOLOAD) : { KEEP(*(.bss.cardlock)) } :guard
 .bss.guard 0x00897F80 (NOLOAD) : { *(.bss.guard*) } :guard
 .bss 0x04500000 (NOLOAD) : {
   __lut_bss_start = .;
   *(.bss*) *(COMMON)
   __lut_bss_data_end = .;
   /* Shared menu block near the end of this fixed arena.  The controller
    * reads/writes it by absolute address; lut_ensure_started() skips these
    * bytes while clearing the rest of its BSS. */
   . = 0x0450FF00;
   KEEP(*(.lutshared))
   __lut_bss_end = .;
 } :bss
 /DISCARD/ : { *(.ARM.exidx*) *(.comment*) *(.note*) *(.ARM.attributes*) }
 ASSERT(SIZEOF(.text.lutextra)<=0x6C0,"LUT hook section exceeds its 0x6C0-byte gap")
 ASSERT(SIZEOF(.text)<=0x1f58,"LUT module exceeds its 0x1f58-byte code slot")
 ASSERT(__lut_bss_data_end<=0x0450FF00,"LUT module data overlaps the shared menu block")
 ASSERT(g_lut_shared_reserved==0x0450FF00,"LUT shared menu block moved")
 ASSERT(SIZEOF(.bss)<=0x10000,"LUT module exceeds its 0x10000-byte BSS capacity")
}
