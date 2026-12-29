/* X-T4 2.12 SD-triggered hot-swap controller (fixed, never swapped).
 *
 * .text starts at 0x0089D800, immediately after the 256-entry trampoline
 * table at 0x0089D000..0x0089D800 built by tools/build_xt4_image.py.  The
 * in-image guard word sits in the remaining zero gap before the table; the
 * mutable state (including the 8 KiB task stack) lives above ffboot in the
 * RAM range the stock emulator left untouched and is cleared by
 * gfx_hotswap_init(). */
PHDRS { code PT_LOAD FLAGS(5); data PT_LOAD FLAGS(6); guard PT_LOAD FLAGS(6); meta PT_LOAD FLAGS(4); }
SECTIONS {
 .text 0x0089D800 : {
   KEEP(*(.text.hotswap_entry))
   *(.text*) *(.rodata*)
 } :code
 .modulemeta 0x0089CE00 : { KEEP(*(.modulemeta*)) } :meta
 .zerobss 0x0089CE10 : { KEEP(*(.zerobss)) } :meta
 .hotswap_guard 0x0089CFF0 (NOLOAD) : { KEEP(*(.hotswap_guard)) } :guard
 .bss 0x044E0000 (NOLOAD) : {
   __hotswap_bss_start = .;
   *(.bss*) *(COMMON)
   __hotswap_bss_end = .;
 } :data
 /DISCARD/ : { *(.ARM.exidx*) *(.comment*) *(.note*) *(.ARM.attributes*) }
 ASSERT(SIZEOF(.text)<=0x2800,"hot-swap controller exceeds its 0x2800-byte code slot")
 ASSERT(SIZEOF(.bss)<=0x6000,"hot-swap controller exceeds its 0x6000-byte BSS capacity")
}
