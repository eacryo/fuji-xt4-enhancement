/* X-T4 2.12 Slot B: AF + eye modules linked at 0x04510000.
 *
 * The AF BSS remains at its existing fixed address 0x04340000 and is shared
 * with the cold-boot Slot A modules; 0x04510000..0x0452FFFF is the free RAM
 * above ffboot that the stock 2.12 emulator run left zero for 40 guest
 * seconds.  The eye ranker data travels with the slot because it is read-only
 * and must match the code generation. */
PHDRS { code PT_LOAD FLAGS(5); model PT_LOAD FLAGS(4); probe PT_LOAD FLAGS(5); data PT_LOAD FLAGS(6); }
SECTIONS {
 .text 0x04510000 : { *(.text*) *(.rodata*) } :code
 .modulemeta : { KEEP(*(.modulemeta*)) } :code
 .logdeps : { KEEP(*(.logdeps*)) } :code
 .zerobss : { KEEP(*(.zerobss*)) } :code
 .af3features : { KEEP(*(.af3features)) } :code
 .eye_model ALIGN(64) : { KEEP(*(.eye_rank_model)) } :model
 .slot_probe 0x0452FF00 : { KEEP(*(.slot_probe)) } :probe
 .bss 0x04340000 (NOLOAD) : {
   __af3_bss_start = .;
   *(.bss*) *(COMMON)
   __af3_bss_end = .;
 } :data
 /DISCARD/ : { *(.ARM.exidx*) *(.comment*) *(.note*) *(.ARM.attributes*) }
 ASSERT(SIZEOF(.text)<=0x18000,"Slot B AF/eye code exceeds 96 KiB")
 ASSERT(SIZEOF(.eye_model)<=0x1000,"Slot B eye ranker exceeds 4 KiB")
 ASSERT(SIZEOF(.slot_probe)<=0x20,"Slot B execution probe exceeds 32 bytes")
 ASSERT(SIZEOF(.bss)<=2097152,"Slot B exceeds the declared 2 MiB BSS capacity")
}
