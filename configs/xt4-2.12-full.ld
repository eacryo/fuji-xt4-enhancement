/* X-T4 2.12 full experimental AF layout.
 * The larger full build places its module metadata above the eye model so the
 * metadata does not overlap the first trampoline stub at 0x00894C00. */
PHDRS { code PT_LOAD FLAGS(5); meta PT_LOAD FLAGS(4); data PT_LOAD FLAGS(6); extra PT_LOAD FLAGS(5); }
SECTIONS {
 .text 0x890000 : { *(.text*) *(.rodata*) } :code
 .modulemeta 0x89A900 : { *(.modulemeta*) } :meta
 .logdeps 0x89A910 : { *(.logdeps*) } :meta
 .zerobss 0x89A920 : { *(.zerobss*) } :meta
 .af3features 0x89A930 : { KEEP(*(.af3features)) } :meta
 .eye4 0x897200 : { *(.eye4) } :extra
 .bss 0x004340000 (NOLOAD) : {
   __af3_bss_start = .;
   *(.bss*) *(COMMON)
   __af3_bss_end = .;
 } :data
 /DISCARD/ : { *(.ARM.exidx*) *(.comment*) *(.note*) *(.ARM.attributes*) }
 ASSERT(SIZEOF(.text)<=0x4c00,"AF3 full module exceeds its code slot")
 ASSERT(SIZEOF(.eye4)<=0xe00,"fourth-window code exceeds its page")
 ASSERT(SIZEOF(.bss)<=2097152,"AF3 module exceeds the declared BSS capacity")
}
