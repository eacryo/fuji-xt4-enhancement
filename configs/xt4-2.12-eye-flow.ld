/* X-T4 2.12 eye resample/select module (candidate placement).
 * Text sits at 0x899000; the ranker state is deliberately zero-initialized in
 * BSS at 0x00C90000 until an X-T4-calibrated model is embedded. */
PHDRS { code PT_LOAD FLAGS(5); data PT_LOAD FLAGS(6); }
SECTIONS {
 .text 0x899000 : { *(.text*) *(.rodata*) } :code
 .bss 0x00C90000 (NOLOAD) : { *(.bss*) *(COMMON) } :data
 /DISCARD/ : { *(.ARM.exidx*) *(.comment*) *(.note*) *(.ARM.attributes*) }
 ASSERT(SIZEOF(.text)<=0x1000,"eye flow module exceeds its 0x1000-byte slot")
 ASSERT(SIZEOF(.bss)<=0x10000,"eye flow module exceeds its 0x10000-byte BSS capacity")
}
