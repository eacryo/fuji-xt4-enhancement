/* X-T4 2.12 full experimental AF layout.
 * The larger full build places its module metadata above the eye model so the
 * metadata does not overlap the first trampoline stub at 0x00894C00. */
PHDRS { code PT_LOAD FLAGS(5); meta PT_LOAD FLAGS(4); data PT_LOAD FLAGS(6); extra PT_LOAD FLAGS(5); aicode PT_LOAD FLAGS(5); aibss PT_LOAD FLAGS(6); aizmeta PT_LOAD FLAGS(4); }
SECTIONS {
 /* Read-only AI AF PoC code and model weights.  Experimental: this image
  * region is zero in the X-T4 ffboot and must be checked for runtime
  * ownership before any hardware use. */
 .ai_text 0x00860000 : {
   *ai_smlad.o(.text*)
   *ai_nn.o(.text*)
   *ai_models.o(.text* .rodata*)
   *ai_tracker_v4.o(.text*)
   *ai_af_xt4_readonly.o(.text* .rodata*)
   *ai_fn_bridge.o(.text*)
 } :aicode
 ASSERT(SIZEOF(.ai_text)<=0x2B000,"AI AF PoC exceeds zero image region")
 .text 0x890000 : { *(.text*) *(.rodata*) } :code
 .modulemeta 0x89A900 : { *(.modulemeta*) } :meta
 .logdeps 0x89A910 : { *(.logdeps*) } :meta
 .zerobss 0x89A920 : { *(.zerobss) } :meta
 .af3features 0x89A930 : { KEEP(*(.af3features)) } :meta
 .aizerobss 0x0089AF00 : { KEEP(*(.zerobss.ai)) } :aizmeta
 .eye4 0x897200 : { *(.eye4) } :extra
 .bss 0x004340000 (NOLOAD) : {
   __af3_bss_start = .;
   *(EXCLUDE_FILE(*ai_smlad.o *ai_nn.o *ai_models.o *ai_tracker_v4.o *ai_af_xt4_readonly.o) .bss*)
   *(COMMON)
   __af3_bss_end = .;
 } :data
 /* Experimental AI AF runtime memory: starts after the 128 KiB hot-swap
  * Slot B (0x04510000..0x04530000) and must remain below 0x045E0000. */
 .ai_bss 0x04530000 (NOLOAD) : {
   __ai_bss_start = .;
   *ai_smlad.o(.bss*)
   *ai_nn.o(.bss*)
   *ai_models.o(.bss* .ws_c1 .ws_c3)
   *ai_tracker_v4.o(.bss*)
   *ai_af_xt4_readonly.o(.bss*)
   __ai_bss_end = .;
 } :aibss
 /DISCARD/ : { *(.ARM.exidx*) *(.comment*) *(.note*) *(.ARM.attributes*) }
ASSERT(SIZEOF(.text)<=0x4200,"AF3 full module exceeds its code slot")
 ASSERT(SIZEOF(.eye4)<=0xe00,"fourth-window code exceeds its page")
/* Keep the shortcut tables (0x045D0000..), AF/MF AI-mode block and child
 * table (0x045DF000..0x045E0000) outside __ai_bss_start..__ai_bss_end so the
 * runtime BSS clearing never wipes them.  gfx_lut_menu_init() installs them. */
ASSERT(SIZEOF(.ai_bss)<=0xA0000,"AI AF read-only runtime exceeds 0x4530000..0x45D0000")
 ASSERT(SIZEOF(.bss)<=2097152,"AF3 module exceeds the declared BSS capacity")
}
