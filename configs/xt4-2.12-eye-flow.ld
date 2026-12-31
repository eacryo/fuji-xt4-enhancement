/* X-T4 2.12 eye resample/select module.
 * Text sits at 0x899000. The zero-initialized ranker state stays in the
 * ffboot image at 0x0089B000, in the gap the stock emulator did not touch for
 * 40 guest seconds; 0x00C90000 was inside stock module3/4 runtime BSS. */
PHDRS { code PT_LOAD FLAGS(5); meta PT_LOAD FLAGS(4); data PT_LOAD FLAGS(6); }
SECTIONS {
 .text 0x899000 : { *(.text*) *(.rodata*) } :code
 .modulemeta 0x89A8A0 : { KEEP(*(.modulemeta*)) } :meta
 .logdeps 0x89A8B0 : { KEEP(*(.logdeps*)) } :meta
 .bss 0x0089B000 (NOLOAD) : { *(.bss*) *(COMMON) } :data
 /DISCARD/ : { *(.ARM.exidx*) *(.comment*) *(.note*) *(.ARM.attributes*) }
/* The legacy non-logging eye_flow.elf is larger than the v31 film-controller
 * safe window; the runtime Slot A validator now rejects such a container. */
ASSERT(SIZEOF(.text)<=0x1000,"eye flow module exceeds its 0x1000-byte slot")
 ASSERT(SIZEOF(.bss)<=0x5000,"eye flow module exceeds its 0x5000-byte BSS capacity")
}
