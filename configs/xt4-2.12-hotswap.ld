/* X-T4 2.12 SD-triggered hot-swap controller (fixed, never swapped).
 *
 * .text starts at 0x0089C008, after the 256-entry trampoline table at
 * 0x0089B000..0x0089B800 and the small metadata/guard area at
 * 0x0089B800..0x0089B830.  The logger guard at 0x0089C000..0x0089C007 belongs
 * to logger.elf and must not be overwritten; the
 * mutable state (including the 8 KiB task stack) lives above ffboot in the
 * RAM range the stock emulator left untouched and is cleared by
 * gfx_hotswap_init(). */
PHDRS { code PT_LOAD FLAGS(5); data PT_LOAD FLAGS(6); guard PT_LOAD FLAGS(6); meta PT_LOAD FLAGS(4); }
SECTIONS {
 .text 0x0089C008 : {
   KEEP(*(.text.hotswap_entry))
   *(.text*) *(.rodata*)
 } :code
 .modulemeta 0x0089B810 : { KEEP(*(.modulemeta*)) } :meta
 .zerobss 0x0089B820 : { KEEP(*(.zerobss)) } :meta
 .hotswap_guard 0x0089B800 (NOLOAD) : { KEEP(*(.hotswap_guard)) } :guard
 .bss 0x044E0000 (NOLOAD) : {
   __hotswap_bss_start = .;
   *(.bss*) *(COMMON)
   __hotswap_bss_end = .;
 } :data
 /DISCARD/ : { *(.ARM.exidx*) *(.comment*) *(.note*) *(.ARM.attributes*) }
 ASSERT(SIZEOF(.text)<=0x3FF8,"hot-swap controller exceeds its 0x3FF8-byte code slot")
 ASSERT(SIZEOF(.bss)<=0x6000,"hot-swap controller exceeds its 0x6000-byte BSS capacity")
}
