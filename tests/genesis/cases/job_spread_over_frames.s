; quirk: a long job the vertical blank stops part way: a routine it calls saves where the job was from the
; quirk: exception's frame and puts a place of its own there, for its RTE; the next call goes on with the job
; quirk: (it pushes the place and the status, and RTE): the job runs as a coroutine on a stack of its own. (The
; quirk: job goes on with a status of its own: the C's flags where an interrupt is taken are only those still read)
; frames: 180
; expect-log: problems:\s+0$
; expect-log: a routine writes over its interrupt's frame

JOB_PC     equ WORK
JOB_ACTIVE equ WORK+6
JOB_SAVED  equ WORK+7
JOBS       equ WORK+8

case_init:
        rts

; the vertical blank's callee: the exception's frame is above the registers the skeleton saved (60 bytes) and
; this routine's return address (4 bytes)
case_vblank:
        tst.b   JOB_ACTIVE
        beq.s   .done
        clr.b   JOB_ACTIVE
        move.l  66(sp), JOB_PC
        move.b  #1, JOB_SAVED
        move.l  #job_stopped, 66(sp)
.done:
        rts

case_frame:
        jsr     job_run
        addq.l  #1, JOBS
        rts

job_run:
        tst.b   JOB_SAVED
        beq.s   .fresh
        move.w  #$2700, sr
        clr.b   JOB_SAVED
        move.b  #1, JOB_ACTIVE
        move.l  JOB_PC, -(sp)
        move.w  #$2300, -(sp)
        rte
.fresh:
        move.b  #1, JOB_ACTIVE
        move.w  #9999, d1
        move.l  STATE, d0
.loop:
        rol.l   #1, d0
        addq.l  #3, d0
        move.l  d0, STATE
        dbf     d1, .loop
        clr.b   JOB_ACTIVE
        rts

; where a stopped job goes from the vertical blank's RTE: back to job_run's caller
job_stopped:
        rts
