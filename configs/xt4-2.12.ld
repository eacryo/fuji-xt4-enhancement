/* X-T4 2.12 provisional module layout.
 * The code/BSS placement addresses are NOT yet verified on X-T4; they are
 * inherited as a first candidate and must be confirmed with an emulator or
 * hardware before this image is used. */
PHDRS { code PT_LOAD FLAGS(5); data PT_LOAD FLAGS(6); extra PT_LOAD FLAGS(5); }
SECTIONS {
 .text 0x890000 : { *(.text*) *(.rodata*) } :code

 .eye4 0x897200 : { *(.eye4) } :extra
 ASSERT(SIZEOF(.eye4)<=0xe00,"fourth-window code exceeds its page")

 .bss 0x4930000 (NOLOAD) : { *(.bss*) *(COMMON) } :data
 /DISCARD/ : { *(.ARM.exidx*) *(.comment*) *(.note*) }
 ASSERT(SIZEOF(.text)<=0x4c00,"AF3 module exceeds its code slot")
 ASSERT(SIZEOF(.bss)<=2097152,"AF3 module exceeds the declared BSS capacity")
}
