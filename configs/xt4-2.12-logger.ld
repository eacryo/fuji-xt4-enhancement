/* X-T4 2.12 optional SD diagnostic logger (candidate placement).
 * Text sits in a free zero gap at 0x895000..0x896000; writable BSS is in the
 * zero gap after the eye-flow BSS, and the small initialized .data block (the
 * log path template) sits just above it. All ranges are inside the ffboot
 * image; the builder verifies the base bytes before writing. */
PHDRS { code PT_LOAD FLAGS(5); bss PT_LOAD FLAGS(6); data PT_LOAD FLAGS(6); }
SECTIONS {
 .text 0x00895000 : { *(.text*) *(.rodata*) } :code
 .bss 0x00C91000 (NOLOAD) : { *(.bss*) *(COMMON) } :bss
 .data 0x00C9A000 : { *(.data*) } :data
 /DISCARD/ : { *(.ARM.exidx*) *(.comment*) *(.note*) *(.ARM.attributes*) }
 ASSERT(SIZEOF(.text)<=0x1000,"SD logger exceeds its 0x1000-byte code slot")
 ASSERT(SIZEOF(.data)<=0x1000,"SD logger exceeds its 0x1000-byte data slot")
 ASSERT(SIZEOF(.bss)<=0x9000,"SD logger exceeds its 0x9000-byte BSS capacity")
}
