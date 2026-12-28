/* X-T4 2.12 optional SD diagnostic logger (candidate placement).
 * Text/rodata sit in a free zero gap at 0x895000..0x896000; all writable state
 * (including the initialized log path copy) is in BSS after the eye-flow BSS.
 * There is deliberately no writable initialized .data segment. */
PHDRS { code PT_LOAD FLAGS(5); bss PT_LOAD FLAGS(6); }
SECTIONS {
 .text 0x00895000 : { *(.text*) *(.rodata*) } :code
 .bss 0x00C91000 (NOLOAD) : { *(.bss*) *(COMMON) } :bss
 /DISCARD/ : { *(.ARM.exidx*) *(.comment*) *(.note*) *(.ARM.attributes*) }
 ASSERT(SIZEOF(.text)<=0x1000,"SD logger exceeds its 0x1000-byte code slot")
 ASSERT(SIZEOF(.bss)<=0x9000,"SD logger exceeds its 0x9000-byte BSS capacity")
}
