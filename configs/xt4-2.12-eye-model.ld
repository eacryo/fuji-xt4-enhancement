/* X-T4 2.12 eye model and logging variant.
 * Code stays at 0x899000 and the 2200-byte ranker at 0x89A000. ABI metadata
 * sits in the gap before the AF module metadata at 0x89A900. */
PHDRS { code PT_LOAD FLAGS(5); model PT_LOAD FLAGS(4); meta PT_LOAD FLAGS(4); data PT_LOAD FLAGS(6); }
SECTIONS {
 .text 0x899000 : { *(.text*) *(.rodata*) } :code
 .eye_model 0x89A000 : { KEEP(*(.eye_rank_model)) } :model
 .modulemeta 0x89A8A0 : { KEEP(*(.modulemeta*)) } :meta
 .logdeps 0x89A8B0 : { KEEP(*(.logdeps*)) } :meta
 .bss 0x0089B000 (NOLOAD) : { *(.bss*) *(COMMON) } :data
 /DISCARD/ : { *(.ARM.exidx*) *(.comment*) *(.note*) *(.ARM.attributes*) }
 ASSERT(SIZEOF(.text)<=0x1000,"eye flow model logging exceeds its 0x1000-byte code slot")
 ASSERT(SIZEOF(.eye_model)<=0x8A0,"eye flow model overlaps its ABI metadata at 0x89A8A0")
}
