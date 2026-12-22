.code16
.global _start
_start:
  xorw %ax, %ax
  movw %ax, %ds
  movw %ax, %ss
  movw $0x7c00, %sp
  sti
  movw $pattern, %si
  movw $0xe9, %dx
  movb $'R', %al
  outb %al, %dx
again:
  xorw %ax, %ax
  int $0x16
  cmpb $27, %al
  je again
  cmpb (%si), %al
  jne fail
  incw %si
  movw $0xe9, %dx
  movb $0x2e, %al
  outb %al, %dx
  cmpb $0, (%si)
  jne again
  movb $'P', %al
  jmp done
fail:
  movb $'F', %al
done:
  movw $0xe9, %dx
  outb %al, %dx
loop:
  hlt
  jmp loop
pattern:
  .rept 6
  .ascii "abccxyz12A!"
  .endr
  .asciz "b"
.org 510
.word 0xaa55
