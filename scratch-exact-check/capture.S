
.section .multiboot,"a"
.align 4
.long 0x1badb002,0,-0x1badb002
.section .text
.global _start,snapshot_a,snapshot_b
_start:
    movl %cr0, %eax
    andl $0xfffffff3, %eax
    movl %eax, %cr0
    fninit
    fldl source_value
    fistpl rounded_value
snapshot_a:
    fldcw downward
    fldl source_value
    fistpl rounded_value
snapshot_b:
    hlt
    jmp snapshot_b
.section .data
.global source_value,rounded_value
source_value: .double 3.5
downward: .short 0x077f
rounded_value: .long 0
