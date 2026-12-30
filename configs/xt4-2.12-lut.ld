/* X-T4 2.12 Phase 2a SD-card LUT loader.
 * Code sits in the free 0x896000..0x898000 gap (logger metadata ends 0x895f50,
 * eye_window36 starts 0x898000).  ABI metadata stays in the same image gap.
 * The 32 KiB LUT table, 8 KiB read piece, 8 KiB task stack and parser state
 * live above ffboot in RAM that the stock application-start emulator run left
 * untouched; gfx_lut_ensure_started() clears that range before first use and
 * the .zerobss metadata names it exactly.  Only small guard words remain in
 * the ffboot image so the loader provides their initial zero. */
PHDRS { code PT_LOAD FLAGS(5); meta PT_LOAD FLAGS(4); guard PT_LOAD FLAGS(6); bss PT_LOAD FLAGS(6); }
SECTIONS {
 .text 0x00896000 : { *(.text*) *(.rodata*) } :code
 /* Phase 2a grows the loader by ~0x300 bytes.  Keep the shared card-lock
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
   __lut_bss_end = .;
 } :bss
 /DISCARD/ : { *(.ARM.exidx*) *(.comment*) *(.note*) *(.ARM.attributes*) }
 ASSERT(SIZEOF(.text)<=0x1f58,"LUT module exceeds its 0x1f58-byte code slot")
 ASSERT(SIZEOF(.bss)<=0x10000,"LUT module exceeds its 0x10000-byte BSS capacity")
}
