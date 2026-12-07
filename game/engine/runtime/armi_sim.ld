/* linker script for the Unicorn harness image (loaded at 0x10000000) */
ENTRY(armi_common_entry)
SECTIONS
{
    . = 0x10000000;
    .text : { *(.text*) *(.rodata*) }
    .data : { *(.data*) }
    .bss (NOLOAD) : { *(.bss*) *(COMMON) }
    /DISCARD/ : { *(.ARM.exidx*) *(.ARM.attributes) *(.comment) }
}
