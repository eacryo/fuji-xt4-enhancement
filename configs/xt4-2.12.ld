/* X-T4 2.12 provisional module layout.
 * Code/stub/eye4 addresses are candidates inside the free region below the
 * stock language_data reservation at 0x008A0000; the BSS candidate starts at
 * 0x00B00000, immediately after the stock font_resources reservation
 * (0x009A0000..0x00B00000), inside the X-T4-SDboot ffboot image. The chosen
 * BSS range is zero in the base ffboot and has no static references in the
 * stock sec0..sec3 images, but runtime freedom has not been confirmed on a
 * camera or emulator. */
PHDRS { code PT_LOAD FLAGS(5); data PT_LOAD FLAGS(6); extra PT_LOAD FLAGS(5); }
SECTIONS {
 .text 0x890000 : { *(.text*) *(.rodata*) } :code
 .modulemeta : { *(.modulemeta*) } :code
 .logdeps : { *(.logdeps*) } :code

 .eye4 0x897200 : { *(.eye4) } :extra
 ASSERT(SIZEOF(.eye4)<=0xe00,"fourth-window code exceeds its page")

 .bss 0x00B00000 (NOLOAD) : { *(.bss*) *(COMMON) } :data
 /DISCARD/ : { *(.ARM.exidx*) *(.comment*) *(.note*) }
 ASSERT(SIZEOF(.text)<=0x4c00,"AF3 module exceeds its code slot")
 ASSERT(SIZEOF(.bss)<=2097152,"AF3 module exceeds the declared BSS capacity")
}
