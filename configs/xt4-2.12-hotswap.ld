/* X-T4 2.12 SD-triggered hot-swap controller (fixed, never swapped).
 *
 * .text starts at 0x0089C008, after the 256-entry trampoline table at
 * 0x0089B000..0x0089B800 and the small metadata/guard area at
 * 0x0089B800..0x0089B830.  The logger guard at 0x0089C000..0x0089C007 belongs
 * to logger.elf and must not be overwritten; the
 * mutable state (including the 8 KiB task stack) lives above ffboot in the
 * RAM range the stock emulator left untouched and is cleared by
 * gfx_hotswap_init(). */
PHDRS { code PT_LOAD FLAGS(5); menu PT_LOAD FLAGS(5); menutask PT_LOAD FLAGS(5); menuhooks PT_LOAD FLAGS(5); extra PT_LOAD FLAGS(5); data PT_LOAD FLAGS(6); guard PT_LOAD FLAGS(6); meta PT_LOAD FLAGS(4); }
SECTIONS {
 .text.lutmenu 0x00898480 : { KEEP(*(.text.lutmenu)) *(.rodata.lutmenu*) } :menu
 .text.lutmenu_task 0x008995A0 : { KEEP(*(.text.lutmenu_task*)) } :menutask
 .text.lutmenu_hooks 0x0089B830 : { KEEP(*(.text.lutmenu_hooks*)) } :menuhooks
 /* Free gap between the fixed AF text (ends 0x89413c) and the AF hook
  * stubs (begin 0x894c00).  Keep the film/LUT UI extension here so the
  * original top-level fixed sections do not grow into their guards. */
 .text.film_extra 0x00894200 : { KEEP(*(.text.film_extra*)) *(.rodata.film_extra*) } :extra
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
 ASSERT(SIZEOF(.text.lutmenu)<=0xB80,"LUT menu init section exceeds its 0xB80-byte gap")
 ASSERT(SIZEOF(.text.lutmenu_task)<=0xA60,"LUT menu task section exceeds its 0xA60-byte gap")
 ASSERT(SIZEOF(.text.lutmenu_hooks)<=0x7D0,"LUT menu hooks section exceeds its 0x7D0-byte gap")
 ASSERT(SIZEOF(.text.film_extra)<=0xA00,"film extra section exceeds its 0xA00-byte gap")
 ASSERT(SIZEOF(.text)<=0x3FF8,"hot-swap controller exceeds its 0x3FF8-byte code slot")
 /* The film-simulation extension owns RAM copies of the still, movie, Fn,
  * flat/BKT and RAW tables.  The controller's private BSS may extend to
  * 0x9000; emulator runs leave 0x044E8200..0x044E8FFF untouched (the next
  * fixed module, LUT BSS, starts at 0x04500000). */
 ASSERT(SIZEOF(.bss)<=0x9000,"hot-swap controller exceeds its 0x9000-byte BSS capacity")
}
