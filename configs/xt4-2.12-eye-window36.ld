/* X-T4 2.12 eye missing-retry helper (candidate placement).
 * 0x898000..0x898400 is free in the selected X-T4-SDboot ffboot image; the
 * 0x898400..0x898480 slot is filled by the eye_missing_retry hook stub. */
PHDRS { code PT_LOAD FLAGS(5); meta PT_LOAD FLAGS(4); }
SECTIONS {
 .text 0x898000 : { *(.text*) *(.rodata*) } :code
 .modulemeta 0x89A8C0 : { KEEP(*(.modulemeta*)) } :meta
 /DISCARD/ : { *(.ARM.exidx*) *(.comment*) *(.note*) *(.ARM.attributes*) }
 ASSERT(SIZEOF(.text)<=0x400,"eye missing-retry helper exceeds its 0x400-byte slot")
}
