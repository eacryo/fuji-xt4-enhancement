/* X-T4 2.12 optional SD diagnostic logger.
 * Text/rodata sit at 0x895000. The large writable state is above ffboot in
 * RAM the stock emulator left untouched; gfx_sd_log_init() clears it before
 * first use. Only the pre-init guard words (active/started) remain in the
 * zero gap at 0x89C000 inside the image, because the loader does not zero
 * memory outside ffboot. There is deliberately no writable .data segment. */
PHDRS { code PT_LOAD FLAGS(5); meta PT_LOAD FLAGS(4); bss PT_LOAD FLAGS(6); guard PT_LOAD FLAGS(6); }
SECTIONS {
 .text 0x00895000 : { *(.text*) *(.rodata*) } :code
 .zerobss : { KEEP(*(.zerobss)) } :code
 .modulemeta 0x00895F40 : { KEEP(*(.modulemeta*)) } :meta
 .bss.guard 0x0089C000 (NOLOAD) : { *(.bss.guard*) } :guard
 .bss 0x0044D0000 (NOLOAD) : {
   __logger_bss_start = .;
   *(.bss*) *(COMMON)
   __logger_bss_end = .;
 } :bss
 /DISCARD/ : { *(.ARM.exidx*) *(.comment*) *(.note*) *(.ARM.attributes*) }
 ASSERT(SIZEOF(.text)<=(0x895F40-0x895000),"SD logger exceeds its code slot before .modulemeta")
 ASSERT(SIZEOF(.bss)<=0x9000,"SD logger exceeds its 0x9000-byte BSS capacity")
}
