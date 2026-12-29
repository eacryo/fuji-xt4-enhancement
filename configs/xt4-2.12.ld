/* X-T4 2.12 module layout.
 * Code and hook stubs live in the 0x00890000..0x008A0000 gap before the stock
 * language_data runtime buffer. The old 0x00B00000 BSS candidate lies in the
 * stock module3 BSS (openfugaku recovery recipe plan.bss) and was overwritten
 * during an emulator boot. The BSS now sits above the ffboot image in RAM that
 * the stock emulator run left untouched for 40 guest seconds; this loader does
 * not zero memory outside ffboot, so gfx_af3_native_init() clears the range
 * before its first use. Recheck on hardware when a real RAM map is available. */
PHDRS { code PT_LOAD FLAGS(5); data PT_LOAD FLAGS(6); extra PT_LOAD FLAGS(5); }
SECTIONS {
 .text 0x890000 : { *(.text*) *(.rodata*) } :code
 .modulemeta : { *(.modulemeta*) } :code
 .logdeps : { *(.logdeps*) } :code
 .zerobss : { KEEP(*(.zerobss)) } :code
 .af3features : { KEEP(*(.af3features)) } :code

 .eye4 0x897200 : { *(.eye4) } :extra
 ASSERT(SIZEOF(.eye4)<=0xe00,"fourth-window code exceeds its page")

 .bss 0x004340000 (NOLOAD) : {
   __af3_bss_start = .;
   *(.bss*) *(COMMON)
   __af3_bss_end = .;
 } :data
 /DISCARD/ : { *(.ARM.exidx*) *(.comment*) *(.note*) }
 ASSERT(SIZEOF(.text)<=0x4c00,"AF3 module exceeds its code slot")
 ASSERT(SIZEOF(.bss)<=2097152,"AF3 module exceeds the declared BSS capacity")
}
