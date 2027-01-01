; ============================================================================
; mk9_status_v2 - MK9 (SH68F903A) seven-state status LED engine, firmware A v2
; Origin: 0x5A00 code (dispatcher), 0x5A40 tick, tables at 0x6000 (tables.inc)
; Assembler: firmware/builder/asm8051.py (restricted MCS-51 subset, 2 passes)
;
; Locked config (firmware/config/lighting_config.json):
;   light_up_curve = inhale_peak (HTML data-curve index 1, 0-based), speed 0.9,
;   endpointCount 0, 7 states 0..6, transitions 250/100/250 ms real time.
;   Continuous-breathing light-up curve is NOT compiled.
;
; Entry contract:
;   0x5A00 disp_start : patched 0x05 dispatcher. A = report[1], DPTR=0x1101.
;                       A=0x75 -> ADD A,#8B; LJMP 0x5795 (ISP preserved).
;                       A=0x53 -> state=XRAM[0x1102]; accept only 0..6 and only
;                       if different from XRAM[0x0C80]; then finish EP0 via the
;                       original 0x42EA sequence (ANL 0x9B,#0xF0; ORL 0x97,#0x04)
;                       followed by the original 0x42F0 RET. Unknown 0x05
;                       subcommands also exit through 0x42EA so the host does
;                       not wait for the USB timeout. 0x75 still goes to ISP.
;   0x5A40 tick_start : per-main-loop tick, LCALL from patched 0x3A07.
;                       Ends with LJMP 0x4412 so its RET returns to 0x3A0A.
;
; Timebase: reads XRAM 0x0AF9 (high) / 0x0AFA (low), the original 1 ms Timer2
; counter (hi-lo-hi tear-safe read). The main-loop frame runs about every 8 ms
; (Timer2 sets 0x28.2 every 8 ticks); the engine uses the measured delta, so it
; is independent of frame rate. Animation time is 0.9x real time via fractional
; accumulation; transition elapsed is real ms. Main-loop tick quantum is ~8 ms.
; ============================================================================

; ---------------------------- XRAM layout (0x0C80..0x0CDF) -----------------
XR_STATE        EQU 0x0C80   ; latched state 0..6 (written by 0x53 only)
XR_MODE_ACTIVE  EQU 0x0C81   ; engine owns 0x08CF while in mode 12
XR_ENG_STATE    EQU 0x0C82   ; currently displayed state
XR_LAST_L       EQU 0x0C83   ; last 1 ms counter low
XR_LAST_H       EQU 0x0C84   ; last 1 ms counter high
XR_TRANS_ACTIVE EQU 0x0C85   ; transition overlay active
XR_TRANS_FADE   EQU 0x0C86   ; fade-out ms (0 or CFG_TRANS_FADE)
XR_TRANS_EL_L   EQU 0x0C87   ; transition elapsed real ms low
XR_TRANS_EL_H   EQU 0x0C88   ; transition elapsed real ms high
XR_FRAC10       EQU 0x0C89   ; 0.9x fraction accumulator (0..9)
XR_GEN_LO       EQU 0x0C8A   ; breathing wave position Q8.8 low
XR_GEN_HI       EQU 0x0C8B   ; breathing wave position Q8.8 high (= index)
XR_GEN_REM      EQU 0x0C8C   ; breathing wave step remainder
XR_RUNT_L       EQU 0x0C8D   ; run timer low (fill ms / leg 1/16 ms)
XR_RUNT_H       EQU 0x0C8E   ; run timer high
XR_RUN_MODE     EQU 0x0C8F   ; 0 = fill phase, 1 = leg phase
XR_RUN_LEG      EQU 0x0C90   ; 0 = first leg, 1 = right->left, 2 = left->right
XR_ERR_PARITY   EQU 0x0C91   ; error phase parity 0/1
XR_ERR_MS       EQU 0x0C92   ; error phase timer 0..CFG_ERR_PHASE-1
XR_DV           EQU 0x0C93   ; virtual ms advanced this tick
XR_ANIM_L       EQU 0x0C94   ; running-state anim_t (virtual ms since state start) low
XR_ANIM_H       EQU 0x0C95   ; running-state anim_t high
XR_SNAP         EQU 0x0C98   ; 12 bytes fade-out snapshot (F1..F12)
XR_LEVELS       EQU 0x0CA4   ; 12 bytes last visible levels (F1..F12)
XR_AGES         EQU 0x0CB0   ; 12 x 16-bit activeSince+1 (FFFF=inactive), lo,hi
XR_SCRATCH      EQU 0x0CC8   ; 24-byte window weight scratch (21 used)

STUB_ISP        EQU 0x5795
RET_05          EQU 0x42F0
EP0_DONE        EQU 0x42EA   ; original EP0 completion sequence, falls through to RET at 0x42F0
TICK_NEXT       EQU 0x4412
CMD_ISP         EQU 0x75
CMD_STATUS      EQU 0x53
MODE12_BIT      EQU 0x13     ; bit address of 0x22.3

; ============================================================================
; 0x5A00 - 0x05 command dispatcher (hook at 0x42DE..0x42E1 = 02 5A 00 00)
; ============================================================================
        ORG 0x5A00
disp_start:
        CJNE A, #CMD_ISP, disp_not_isp
        ADD  A, #0x8B           ; reproduce original 0x75 path (A=0, C=1)
        LJMP STUB_ISP
disp_not_isp:
        CJNE A, #CMD_STATUS, disp_done
        MOV  DPTR, #0x1102
        MOVX A, @DPTR           ; state = report[2]
        MOV  R7, A
        CLR  C
        SUBB A, #7
        JNC  disp_done          ; >6 ignored
        MOV  DPTR, #XR_STATE
        MOVX A, @DPTR
        XRL  A, R7
        JZ   disp_done          ; same state -> pure no-op
        MOV  DPTR, #XR_STATE
        MOV  A, R7
        MOVX @DPTR, A
disp_done:
        LJMP EP0_DONE
disp_end:

; ============================================================================
; 0x5A40 - per-frame engine tick (hook at 0x3A07..0x3A09 = 12 5A 40)
; v3: non-running targets run 1000ms real full-bright + 1000ms real fade-to-
;     dark, then target starts at t=0; running target enters directly at t=0.
; ============================================================================
        ORG 0x5A40
tick_start:
        JB   MODE12_BIT, tick_in_mode
tick_off:
        MOV  DPTR, #XR_MODE_ACTIVE
        CLR  A
        MOVX @DPTR, A
        MOV  DPTR, #XR_TRANS_ACTIVE
        MOVX @DPTR, A          ; leaving mode12 cancels any transition
        LJMP TICK_NEXT
tick_in_mode:
        LCALL read_ms           ; R6=hi, R7=lo of 0x0AF9:0x0AFA (mod 1000)
        MOV  DPTR, #XR_MODE_ACTIVE
        MOVX A, @DPTR
        JNZ  tick_active
        LJMP tick_init
tick_active:
        ; ---- mode 12 active: check displayed target-state change ----
        MOV  DPTR, #XR_STATE
        MOVX A, @DPTR
        MOV  R4, A              ; new state
        CLR  C
        SUBB A, #7
        JNC  tick_nochange      ; invalid state byte ignored
        MOV  DPTR, #XR_ENG_STATE
        MOVX A, @DPTR
        XRL  A, R4
        JZ   tick_nochange
        LJMP tick_state_change  ; valid state != current target state

tick_nochange:
        ; ---- delta = (now - last) mod 1000 (R4 lo, R5 hi) ----
        MOV  DPTR, #XR_LAST_H
        MOVX A, @DPTR
        MOV  R5, A
        MOV  DPTR, #XR_LAST_L
        MOVX A, @DPTR
        MOV  R2, A
        MOV  DPTR, #XR_LAST_H
        MOV  A, R6
        MOVX @DPTR, A
        MOV  DPTR, #XR_LAST_L
        MOV  A, R7
        MOVX @DPTR, A
        MOV  A, R7
        CLR  C
        SUBB A, R2
        MOV  R4, A              ; delta lo
        MOV  A, R6
        SUBB A, R5
        MOV  R5, A              ; delta hi
        JNC  tn_no_wrap
        MOV  A, R4
        ADD  A, #0xE8
        MOV  R4, A
        MOV  A, R5
        ADDC A, #0x03
        MOV  R5, A
tn_no_wrap:
        MOV  A, R4
        ORL  A, R5
        JZ   tick_exit          ; no real time elapsed
        ; ---- transition active? update real elapsed, freeze state animation ----
        MOV  DPTR, #XR_TRANS_ACTIVE
        MOVX A, @DPTR
        JZ   tn_anim
        MOV  DPTR, #XR_TRANS_EL_L
        MOVX A, @DPTR
        ADD  A, R4
        MOVX @DPTR, A
        MOV  DPTR, #XR_TRANS_EL_H
        MOVX A, @DPTR
        ADDC A, R5
        MOVX @DPTR, A
        ; if elapsed >= CFG_TRANS_END -> finish transition, target starts at t=0
        MOV  DPTR, #XR_TRANS_EL_L
        MOVX A, @DPTR
        MOV  R2, A
        MOV  DPTR, #XR_TRANS_EL_H
        MOVX A, @DPTR
        MOV  R3, A
        CLR  C
        MOV  A, R2
        SUBB A, #(CFG_TRANS_END & 0xFF)
        MOV  A, R3
        SUBB A, #(CFG_TRANS_END >> 8)
        JC   tn_trans_frame
        MOV  DPTR, #XR_TRANS_ACTIVE
        CLR  A
        MOVX @DPTR, A
        MOV  DPTR, #XR_DV
        MOVX @DPTR, A
        LJMP tick_base_render
tn_trans_frame:
        MOV  DPTR, #XR_DV
        CLR  A
        MOVX @DPTR, A
        LJMP tick_trans_render
tn_anim:
        ; ---- animation path: clamp delta to 100ms, accumulate 0.9x virtual ms ----
        MOV  A, R5
        JNZ  tn_cap
        MOV  A, R4
        CLR  C
        SUBB A, #101
        JC   tn_small
tn_cap:
        MOV  R4, #100
tn_small:
        MOV  DPTR, #XR_FRAC10
        MOVX A, @DPTR
        MOV  R2, A              ; frac (0..9)
        MOV  R3, #0             ; dv
tn_vloop:
        MOV  A, R2
        ADD  A, #CFG_SPEED_NUM
        MOV  R2, A
        CLR  C
        SUBB A, #CFG_SPEED_DEN
        JC   tn_nostep
        MOV  R2, A
        INC  R3
tn_nostep:
        DJNZ R4, tn_vloop
        MOV  DPTR, #XR_FRAC10
        MOV  A, R2
        MOVX @DPTR, A
        MOV  DPTR, #XR_DV
        MOV  A, R3
        MOVX @DPTR, A
        MOV  A, R3
        JZ   tick_exit          ; dv == 0 -> animation frame unchanged
        LJMP tick_base_render
tick_exit:
        LJMP TICK_NEXT

tick_init:
        ; ---- first tick in mode 12: take over, no transition, target t=0 ----
        MOV  DPTR, #XR_MODE_ACTIVE
        MOV  A, #1
        MOVX @DPTR, A
        MOV  DPTR, #XR_STATE
        MOVX A, @DPTR
        MOV  R4, A
        CLR  C
        SUBB A, #7
        JC   init_ok
        MOV  R4, #0
init_ok:
        LCALL store_eng_last    ; eng_state=R4, last_ms=now
        LCALL reset_anim        ; clears transition/timers/frac/dv/anim/activeSince
        LJMP tick_base_render

tick_state_change:
        ; R4 = new state (valid 0..6, != eng_state); R6:R7 = now
        LCALL store_eng_last
        MOV  A, R4
        CJNE A, #1, tsc_nonrunning
        ; target running: direct entry, no transition, reset animation/tracks, t=0
        LCALL reset_anim
        LJMP tick_base_render
tsc_nonrunning:
        ; non-running target: snapshot current visible levels, start 1000+1000 real transition
        LCALL snapshot_levels   ; levels -> snapshot (12 bytes)
        LCALL reset_anim        ; clears transition/timers/ages/frac/dv/anim
        MOV  DPTR, #XR_TRANS_ACTIVE
        MOV  A, #1
        MOVX @DPTR, A
        MOV  DPTR, #XR_TRANS_EL_L
        CLR  A
        MOVX @DPTR, A
        MOV  DPTR, #XR_TRANS_EL_H
        MOVX @DPTR, A
        LJMP tick_trans_render  ; elapsed=0 -> shows snapshot

; ---- store eng_state = R4, last_ms = R6:R7 ----
store_eng_last:
        MOV  DPTR, #XR_ENG_STATE
        MOV  A, R4
        MOVX @DPTR, A
        MOV  DPTR, #XR_LAST_H
        MOV  A, R6
        MOVX @DPTR, A
        MOV  DPTR, #XR_LAST_L
        MOV  A, R7
        MOVX @DPTR, A
        RET

; ---- read 1 ms counter: 0x0AF9 = high byte, 0x0AFA = low byte ----
read_ms:
        MOV  DPTR, #0x0AF9
        MOVX A, @DPTR
        MOV  R6, A
        MOV  DPTR, #0x0AFA
        MOVX A, @DPTR
        MOV  R7, A
        MOV  DPTR, #0x0AF9
        MOVX A, @DPTR
        XRL  A, R6
        JNZ  read_ms
        RET

; ---- reset runtime: 0x0C85..0x0C95 (trans/timers/frac/dv/anim) + activeSince=FFFF ----
reset_anim:
        MOV  DPTR, #XR_TRANS_ACTIVE
        CLR  A
        MOV  R7, #17
ra_blk:
        MOVX @DPTR, A
        INC  DPTR
        DJNZ R7, ra_blk
        MOV  DPTR, #XR_AGES
        MOV  A, #0xFF
        MOV  R7, #24
ra_ages:
        MOVX @DPTR, A
        INC  DPTR
        DJNZ R7, ra_ages
        RET

; ---- snapshot levels[12] -> snap[12] ----
snapshot_levels:
        MOV  R7, #0
sl_loop:
        MOV  A, R7
        ADD  A, #(XR_LEVELS & 0xFF)
        MOV  DPL, A
        MOV  DPH, #(XR_LEVELS >> 8)
        MOVX A, @DPTR
        MOV  R6, A
        MOV  A, R7
        ADD  A, #(XR_SNAP & 0xFF)
        MOV  DPL, A
        MOV  DPH, #(XR_SNAP >> 8)
        MOV  A, R6
        MOVX @DPTR, A
        INC  R7
        CJNE R7, #12, sl_loop
        RET

; ============================================================================
; tick_base_render: zero levels, run target state animation, then write table
; ============================================================================
tick_base_render:
        MOV  DPTR, #XR_LEVELS
        CLR  A
        MOV  R7, #12
tr_zero:
        MOVX @DPTR, A
        INC  DPTR
        DJNZ R7, tr_zero
        MOV  DPTR, #XR_ENG_STATE
        MOVX A, @DPTR
        JNZ  tb_nonzero
        LJMP tick_write_table
tb_nonzero:
        CJNE A, #1, tr_n1
        LCALL render_running
        LJMP tick_write_table
tr_n1:
        CJNE A, #2, tr_n2
        LCALL render_breath
        LJMP tick_write_table
tr_n2:
        CJNE A, #3, tr_n3
        LCALL render_breath
        LJMP tick_write_table
tr_n3:
        CJNE A, #4, tr_n4
        LCALL render_breath
        LJMP tick_write_table
tr_n4:
        CJNE A, #5, tr_n5
        LCALL render_unread
        LJMP tick_write_table
tr_n5:
        CJNE A, #6, tb_skip
        LCALL render_error
tb_skip:
        LJMP tick_write_table

; ============================================================================
; tick_trans_render: 1000ms real full-bright (snapshot -> all 255), then 1000ms
; real fade to 0.  elapsed<1000: snap+(255-snap)*EASE[elapsed>>2]/256;
; 1000<=elapsed<2000: 255-EASE[(elapsed-1000)>>2] (all 12 keys equal).
; ============================================================================
tick_trans_render:
        MOV  DPTR, #XR_TRANS_EL_L
        MOVX A, @DPTR
        MOV  R4, A
        MOV  DPTR, #XR_TRANS_EL_H
        MOVX A, @DPTR
        MOV  R5, A
        CLR  C
        MOV  A, R4
        SUBB A, #(CFG_TRANS_FULL & 0xFF)
        MOV  A, R5
        SUBB A, #(CFG_TRANS_FULL >> 8)
        JNC  tt_fade
        ; ---- full-bright phase ----
        MOV  A, R4
        RR A
        RR A
        RR A
        ANL  A, #0x1F
        MOV  R2, A
        MOV  A, R5
        MOV  B, #32
        MUL  AB
        ORL  A, R2
        MOV  DPTR, #EASE_TBL
        MOVC A, @A+DPTR
        MOV  R6, A              ; E
        MOV  R0, #0
tt_full_loop:
        MOV  A, R0
        ADD  A, #(XR_SNAP & 0xFF)
        MOV  DPL, A
        MOV  DPH, #(XR_SNAP >> 8)
        MOVX A, @DPTR
        MOV  R1, A              ; snapshot level
        MOV  A, #255
        CLR  C
        SUBB A, R1              ; diff = 255 - snapshot
        MOV  B, R6
        MUL  AB
        ADD  A, #0x80
        MOV  A, B
        ADDC A, #0
        ADD  A, R1              ; round(diff*E/256) + snapshot
        MOV  R2, A
        MOV  A, R0
        ADD  A, #(XR_LEVELS & 0xFF)
        MOV  DPL, A
        MOV  DPH, #(XR_LEVELS >> 8)
        MOV  A, R2
        MOVX @DPTR, A
        INC  R0
        CJNE R0, #12, tt_full_loop
        LJMP tick_write_table
tt_fade:
        ; ---- fade-to-dark phase ----
        MOV  A, R4
        CLR  C
        SUBB A, #(CFG_TRANS_FULL & 0xFF)
        MOV  R4, A
        MOV  A, R5
        SUBB A, #(CFG_TRANS_FULL >> 8)
        MOV  R5, A
        MOV  A, R4
        RR A
        RR A
        RR A
        ANL  A, #0x1F
        MOV  R2, A
        MOV  A, R5
        MOV  B, #32
        MUL  AB
        ORL  A, R2
        MOV  DPTR, #EASE_TBL
        MOVC A, @A+DPTR
        MOV  R6, A
        MOV  A, #255
        CLR  C
        SUBB A, R6
        MOV  R6, A              ; fade level for all keys
        MOV  DPTR, #XR_LEVELS
        MOV  R7, #12
tt_fade_loop:
        MOV  A, R6
        MOVX @DPTR, A
        INC  DPTR
        DJNZ R7, tt_fade_loop
        ; fallthrough to tick_write_table

; ============================================================================
; tick_write_table: clear 126B LED table, write F1..F12 levels, continue 0x4412
; ============================================================================
tick_write_table:
        MOV  DPTR, #0x08CF
        CLR  A
        MOV  R7, #126
ta_zero:
        MOVX @DPTR, A
        INC  DPTR
        DJNZ R7, ta_zero
        MOV  R7, #0
ta_copy:
        MOV  A, R7
        ADD  A, #(XR_LEVELS & 0xFF)
        MOV  DPL, A
        MOV  DPH, #(XR_LEVELS >> 8)
        MOVX A, @DPTR
        MOV  R5, A
        MOV  A, R7
        ADD  A, #0xD1
        MOV  DPL, A
        MOV  DPH, #0x08
        MOV  A, R5
        MOVX @DPTR, A
        INC  R7
        CJNE R7, #12, ta_copy
        LJMP TICK_NEXT

; ============================================================================
; advance_gen: add dv(R4) virtual ms to wave phase using step int(R5) + add(R6)/mod(R7)
; uses XR_GEN_LO/HI (Q8.8 index*256) and XR_GEN_REM; returns wave8 in A
; ============================================================================
advance_gen:
        MOV  DPTR, #XR_GEN_LO
        MOVX A, @DPTR
        MOV  R2, A
        MOV  DPTR, #XR_GEN_HI
        MOVX A, @DPTR
        MOV  R3, A
        MOV  DPTR, #XR_GEN_REM
        MOVX A, @DPTR
        MOV  R1, A
        MOV  A, R4
        JZ   ag_done
ag_loop:
        MOV  A, R2
        ADD  A, R5
        MOV  R2, A
        MOV  A, R3
        ADDC A, #0
        MOV  R3, A
        MOV  A, R1
        ADD  A, R6
        MOV  R1, A
        CLR  C
        SUBB A, R7
        JC   ag_next
        MOV  R1, A
        MOV  A, R2
        ADD  A, #1
        MOV  R2, A
        MOV  A, R3
        ADDC A, #0
        MOV  R3, A
ag_next:
        DJNZ R4, ag_loop
ag_done:
        MOV  DPTR, #XR_GEN_LO
        MOV  A, R2
        MOVX @DPTR, A
        MOV  DPTR, #XR_GEN_HI
        MOV  A, R3
        MOVX @DPTR, A
        MOV  DPTR, #XR_GEN_REM
        MOV  A, R1
        MOVX @DPTR, A
        MOV  A, R3
        MOV  DPTR, #WAVE_TBL
        MOVC A, @A+DPTR
        RET

; ============================================================================
; render_breath: states 2 (approval), 3 (plan), 4 (answer) on F5..F8
; ============================================================================
render_breath:
        MOV  DPTR, #XR_ENG_STATE
        MOVX A, @DPTR
        CJNE A, #4, rb_p_breath
        MOV  R5, #CFG_GEN_ANSWER_INT
        MOV  R6, #CFG_GEN_ANSWER_ADD
        MOV  R7, #CFG_GEN_ANSWER_MOD
        SJMP rb_adv
rb_p_breath:
        MOV  R5, #CFG_GEN_BREATH_INT
        MOV  R6, #CFG_GEN_BREATH_ADD
        MOV  R7, #CFG_GEN_BREATH_MOD
rb_adv:
        MOV  DPTR, #XR_DV
        MOVX A, @DPTR
        MOV  R4, A
        LCALL advance_gen       ; A = wave8
        MOV  B, #CFG_VALLEY_SLOPE
        MUL  AB
        ADD  A, #0x80
        MOV  A, B
        ADDC A, #0
        ADD  A, #CFG_VALLEY_OFF
        MOV  R2, A              ; inner = valley + (1-valley)*wave
        MOV  DPTR, #XR_ENG_STATE
        MOVX A, @DPTR
        CJNE A, #3, rb_weight
        MOV  A, R2
        MOV  B, #CFG_PLAN_SCALE
        MUL  AB
        ADD  A, #0x80
        MOV  A, B
        ADDC A, #0
        MOV  R2, A              ; state 3: * planPeak
rb_weight:
        MOV  R3, #0
rb_kloop:
        MOV  DPTR, #W5_TBL
        MOV  A, R3
        MOVC A, @A+DPTR
        MOV  B, A
        MOV  A, R2
        MUL  AB
        ADD  A, #0x80
        MOV  A, B
        ADDC A, #0
        MOV  R4, A
        MOV  A, R3
        ADD  A, #((XR_LEVELS+4) & 0xFF)
        MOV  DPL, A
        MOV  DPH, #((XR_LEVELS+4) >> 8)
        MOV  A, R4
        MOVX @DPTR, A
        INC  R3
        CJNE R3, #4, rb_kloop
        RET

; ============================================================================
; render_unread: state 5 - F5..F8 fade in from 0 with smoothEase(t/1000), t = state
; animTime (XR_ANIM, 0.9x virtual ms), then hold F5/F8=128, F6/F7=204.
; ============================================================================
render_unread:
        MOV  DPTR, #XR_DV
        MOVX A, @DPTR
        MOV  R4, A
        MOV  DPTR, #XR_ANIM_L
        MOVX A, @DPTR
        ADD  A, R4
        MOV  R2, A
        MOV  DPTR, #XR_ANIM_H
        MOVX A, @DPTR
        ADDC A, #0
        MOV  R3, A
        CLR  C
        MOV  A, R2
        SUBB A, #(CFG_UNREAD_RISE & 0xFF)
        MOV  A, R3
        SUBB A, #(CFG_UNREAD_RISE >> 8)
        JC   ur_store
        MOV  R2, #(CFG_UNREAD_RISE & 0xFF)
        MOV  R3, #(CFG_UNREAD_RISE >> 8)
ur_store:
        MOV  DPTR, #XR_ANIM_L
        MOV  A, R2
        MOVX @DPTR, A
        MOV  DPTR, #XR_ANIM_H
        MOV  A, R3
        MOVX @DPTR, A
        CLR  C
        MOV  A, R2
        SUBB A, #(CFG_UNREAD_RISE & 0xFF)
        MOV  A, R3
        SUBB A, #(CFG_UNREAD_RISE >> 8)
        JNC  ur_hold
        ; rising: E = EASE_TBL[t >> 2]
        MOV  A, R2
        RR A
        RR A
        RR A
        ANL  A, #0x1F
        MOV  R1, A
        MOV  A, R3
        MOV  B, #32
        MUL  AB
        ORL  A, R1
        MOV  DPTR, #EASE_TBL
        MOVC A, @A+DPTR
        MOV  R4, A              ; E
        MOV  R0, #0
ur_loop:
        MOV  DPTR, #W5_TBL
        MOV  A, R0
        MOVC A, @A+DPTR
        MOV  B, R4
        MUL  AB
        ADD  A, #0x80
        MOV  A, B
        ADDC A, #0
        MOV  R5, A
        MOV  A, R0
        ADD  A, #((XR_LEVELS+4) & 0xFF)
        MOV  DPL, A
        MOV  DPH, #((XR_LEVELS+4) >> 8)
        MOV  A, R5
        MOVX @DPTR, A
        INC  R0
        CJNE R0, #4, ur_loop
        RET
ur_hold:
        MOV  R0, #0
uh_loop:
        MOV  DPTR, #W5_TBL
        MOV  A, R0
        MOVC A, @A+DPTR
        MOV  R5, A
        MOV  A, R0
        ADD  A, #((XR_LEVELS+4) & 0xFF)
        MOV  DPL, A
        MOV  DPH, #((XR_LEVELS+4) >> 8)
        MOV  A, R5
        MOVX @DPTR, A
        INC  R0
        CJNE R0, #4, uh_loop
        RET

; ============================================================================
; render_error: state 6 - F5/F7 (phase even) <-> F6/F8 (phase odd), 220 ms anim
; weights F5/F8 = W5[0]/W5[3] = 128, F6/F7 = W5[1]/W5[2] = 204
; ============================================================================
render_error:
        MOV  DPTR, #XR_DV
        MOVX A, @DPTR
        MOV  R4, A
        MOV  DPTR, #XR_ERR_MS
        MOVX A, @DPTR
        ADD  A, R4
        MOV  R5, A
        CLR  C
        SUBB A, #CFG_ERR_PHASE
        JC   er_nowrap
        MOV  DPTR, #XR_ERR_MS
        MOVX @DPTR, A
        MOV  DPTR, #XR_ERR_PARITY
        MOVX A, @DPTR
        XRL  A, #1
        MOVX @DPTR, A
        SJMP er_phase
er_nowrap:
        MOV  DPTR, #XR_ERR_MS
        MOV  A, R5
        MOVX @DPTR, A
er_phase:
        MOV  DPTR, #XR_ERR_PARITY
        MOVX A, @DPTR
        JZ   er_a
        MOV  DPTR, #W5_TBL
        MOV  A, #1
        MOVC A, @A+DPTR
        MOV  R4, A
        MOV  DPTR, #(XR_LEVELS+5)       ; F6 = key5
        MOV  A, R4
        MOVX @DPTR, A
        MOV  DPTR, #W5_TBL
        MOV  A, #3
        MOVC A, @A+DPTR
        MOV  R4, A
        MOV  DPTR, #(XR_LEVELS+7)       ; F8 = key7
        MOV  A, R4
        MOVX @DPTR, A
        RET
er_a:
        MOV  DPTR, #W5_TBL
        CLR  A
        MOVC A, @A+DPTR
        MOV  R4, A
        MOV  DPTR, #(XR_LEVELS+4)       ; F5 = key4
        MOV  A, R4
        MOVX @DPTR, A
        MOV  DPTR, #W5_TBL
        MOV  A, #2
        MOVC A, @A+DPTR
        MOV  R4, A
        MOV  DPTR, #(XR_LEVELS+6)       ; F7 = key6
        MOV  A, R4
        MOVX @DPTR, A
        RET

; ============================================================================
; render_running: state 1 - inhale-peak light-up, 4-key window, Easy Ease legs
; ============================================================================
render_running:
        ; anim_t += dv (16-bit virtual ms since state start; wraps at 65536)
        MOV  DPTR, #XR_DV
        MOVX A, @DPTR
        MOV  R4, A
        MOV  DPTR, #XR_ANIM_L
        MOVX A, @DPTR
        ADD  A, R4
        MOVX @DPTR, A
        MOV  DPTR, #XR_ANIM_H
        MOVX A, @DPTR
        ADDC A, #0
        MOVX @DPTR, A
        MOV  DPTR, #XR_RUN_MODE
        MOVX A, @DPTR
        JZ   rr_fill_go
        LJMP rr_leg
rr_fill_go:

; ---- fill phase (virtual ms 0..719): F1..F4 start every 180 ms ----
        MOV  DPTR, #XR_DV
        MOVX A, @DPTR
        MOV  R4, A
        MOV  DPTR, #XR_RUNT_L
        MOVX A, @DPTR
        ADD  A, R4
        MOV  R2, A
        MOV  DPTR, #XR_RUNT_H
        MOVX A, @DPTR
        ADDC A, #0
        MOV  R3, A              ; R3:R2 = fill timer + dv
        CLR  C
        MOV  A, R2
        SUBB A, #(CFG_FILL_TOTAL & 0xFF)
        MOV  A, R3
        SUBB A, #(CFG_FILL_TOTAL >> 8)
        JC   rr_fill_stay
        ; fill finished: excess ms -> leg timer in 1/16 ms units
        MOV  A, R2
        CLR  C
        SUBB A, #(CFG_FILL_TOTAL & 0xFF)
        MOV  R2, A
        MOV  A, R3
        SUBB A, #(CFG_FILL_TOTAL >> 8)
        MOV  R3, A
        ; excess <= 89 -> low byte only; multiply by 16
        MOV  A, R2
        ANL  A, #0x0F
        SWAP A
        MOV  R7, A
        MOV  A, R2
        ANL  A, #0xF0
        SWAP A
        MOV  R3, A
        MOV  A, R7
        MOV  R2, A
        MOV  DPTR, #XR_RUN_MODE
        MOV  A, #1
        MOVX @DPTR, A
        MOV  DPTR, #XR_RUN_LEG
        CLR  A
        MOVX @DPTR, A
        MOV  DPTR, #XR_RUNT_L
        MOV  A, R2
        MOVX @DPTR, A
        MOV  DPTR, #XR_RUNT_H
        MOV  A, R3
        MOVX @DPTR, A
        LJMP rr_leg_build
rr_fill_stay:
        MOV  DPTR, #XR_RUNT_L
        MOV  A, R2
        MOVX @DPTR, A
        MOV  DPTR, #XR_RUNT_H
        MOV  A, R3
        MOVX @DPTR, A
        ; fillN = 1 + [timer>=180] + [timer>=360] + [timer>=540] into R0
        MOV  R0, #1
        CLR  C
        MOV  A, R2
        SUBB A, #(CFG_FILL_STEP & 0xFF)
        MOV  A, R3
        SUBB A, #(CFG_FILL_STEP >> 8)
        JC   fr_n2
        INC  R0
fr_n2:
        CLR  C
        MOV  A, R2
        SUBB A, #((CFG_FILL_STEP*2) & 0xFF)
        MOV  A, R3
        SUBB A, #((CFG_FILL_STEP*2) >> 8)
        JC   fr_n3
        INC  R0
fr_n3:
        CLR  C
        MOV  A, R2
        SUBB A, #((CFG_FILL_STEP*3) & 0xFF)
        MOV  A, R3
        SUBB A, #((CFG_FILL_STEP*3) >> 8)
        JC   fr_have
        INC  R0
fr_have:
        MOV  DPTR, #(XR_SCRATCH+4)
        CLR  A
        MOV  R7, #12
fr_z:
        MOVX @DPTR, A
        INC  DPTR
        DJNZ R7, fr_z
        MOV  R1, #0
fr_w:
        MOV  DPTR, #WPEAK_TBL
        MOV  A, R1
        MOVC A, @A+DPTR
        MOV  R7, A
        MOV  A, R1
        ADD  A, #((XR_SCRATCH+4) & 0xFF)
        MOV  DPL, A
        MOV  DPH, #((XR_SCRATCH+4) >> 8)
        MOV  A, R7
        MOVX @DPTR, A
        INC  R1
        DJNZ R0, fr_w
        LJMP rr_keys

; ---- leg phase: run_timer in 1/16 virtual ms, period CFG_LEG_PERIOD16 ----
rr_leg:
        MOV  DPTR, #XR_DV
        MOVX A, @DPTR
        MOV  B, #16
        MUL  AB
        MOV  R4, A
        MOV  R5, B
        MOV  DPTR, #XR_RUNT_L
        MOVX A, @DPTR
        ADD  A, R4
        MOV  R2, A
        MOV  DPTR, #XR_RUNT_H
        MOVX A, @DPTR
        ADDC A, R5
        MOV  R3, A
        CLR  C
        MOV  A, R2
        SUBB A, #(CFG_LEG_PERIOD16 & 0xFF)
        MOV  A, R3
        SUBB A, #(CFG_LEG_PERIOD16 >> 8)
        JC   rr_leg_nowrap
        MOV  A, R2
        CLR  C
        SUBB A, #(CFG_LEG_PERIOD16 & 0xFF)
        MOV  R2, A
        MOV  A, R3
        SUBB A, #(CFG_LEG_PERIOD16 >> 8)
        MOV  R3, A
        MOV  DPTR, #XR_RUN_LEG
        MOVX A, @DPTR
        JZ   rr_leg_set1
        CJNE A, #1, rr_leg_set1
        MOV  A, #2
        SJMP rr_leg_setleg
rr_leg_set1:
        MOV  A, #1
rr_leg_setleg:
        MOVX @DPTR, A
rr_leg_nowrap:
        MOV  DPTR, #XR_RUNT_L
        MOV  A, R2
        MOVX @DPTR, A
        MOV  DPTR, #XR_RUNT_H
        MOV  A, R3
        MOVX @DPTR, A
rr_leg_build:
        ; E = LEGEASE[j] + (LEGEASE[j+1]-LEGEASE[j]) * frac / 256
        ; j = leg_timer high byte (R3), frac = leg_timer low byte (R2)
        MOV  A, R2
        MOV  R4, A              ; frac
        MOV  A, R3
        MOV  DPTR, #LEGEASE_TBL
        MOVC A, @A+DPTR         ; cur
        MOV  R5, A
        MOV  A, R3
        INC  A
        MOV  DPTR, #LEGEASE_TBL
        MOVC A, @A+DPTR         ; next
        CLR  C
        SUBB A, R5              ; next - cur
        MOV  B, A
        MOV  A, R4
        MUL  AB                 ; B = high byte of diff*frac
        MOV  A, R5
        ADD  A, B               ; E = cur + interp
        MOV  R2, A
        MOV  DPTR, #XR_RUN_LEG
        MOVX A, @DPTR
        JZ   rr_x_first
        CJNE A, #1, rr_x_even
        ; odd leg: x_fp = rightMax*256 - legSpan*E
        MOV  A, R2
        MOV  B, #CFG_RUN_LEGSPAN
        MUL  AB
        MOV  R5, B
        MOV  R4, A
        CLR  C
        MOV  A, #0x00
        SUBB A, R4
        MOV  R4, A
        MOV  A, #CFG_RUN_RIGHTMAX
        SUBB A, R5
        MOV  R5, A
        SJMP rr_x_ready
rr_x_first:
        MOV  A, R2
        MOV  B, #CFG_RUN_RIGHTMAX
        MUL  AB
        MOV  R4, A
        MOV  R5, B
        SJMP rr_x_ready
rr_x_even:
        MOV  A, R2
        MOV  B, #CFG_RUN_LEGSPAN
        MUL  AB
        MOV  R5, B
        MOV  R4, A
        CLR  C
        MOV  A, R4
        SUBB A, #0x00
        MOV  R4, A
        MOV  A, R5
        SUBB A, #CFG_RUN_OVERHANG
        MOV  R5, A
rr_x_ready:
        ; zero scratch[0..20]
        MOV  DPTR, #XR_SCRATCH
        CLR  A
        MOV  R7, #21
rr_zs:
        MOVX @DPTR, A
        INC  DPTR
        DJNZ R7, rr_zs
        ; 4 window weights linear crossfade: frac=R4, k0=R5
        MOV  R0, #0
rr_wloop:
        MOV  DPTR, #WPEAK_TBL
        MOV  A, R0
        MOVC A, @A+DPTR
        MOV  R7, A              ; W
        MOV  B, A
        MOV  A, R4
        MUL  AB
        MOV  R1, B              ; contribB = (frac*W)>>8
        MOV  R2, A              ; low byte
        MOV  A, R7
        CLR  C
        SUBB A, R1
        MOV  R3, A
        MOV  A, R2
        JZ   rr_nodec
        DEC  R3
rr_nodec:
        MOV  A, R5
        ADD  A, R0
        ADD  A, #4
        ADD  A, #(XR_SCRATCH & 0xFF)
        MOV  DPL, A
        MOV  DPH, #(XR_SCRATCH >> 8)
        MOVX A, @DPTR
        ADD  A, R3
        MOVX @DPTR, A
        INC  DPTR
        MOVX A, @DPTR
        ADD  A, R1
        MOVX @DPTR, A
        INC  R0
        CJNE R0, #4, rr_wloop

; ---- shared key processing for fill/leg: activeSince + inhale table + levels ----
rr_keys:
        MOV  DPTR, #XR_ANIM_L
        MOVX A, @DPTR
        MOV  R4, A              ; anim_t low
        MOV  DPTR, #XR_ANIM_H
        MOVX A, @DPTR
        MOV  R5, A              ; anim_t high
        MOV  DPTR, #XR_RUN_MODE
        MOVX A, @DPTR
        MOV  R6, A              ; 0 fill / 1 leg
        MOV  R0, #0             ; key index
rr_kloop:
        MOV  A, R0
        ADD  A, #((XR_SCRATCH+4) & 0xFF)
        MOV  DPL, A
        MOV  DPH, #((XR_SCRATCH+4) >> 8)
        MOVX A, @DPTR
        MOV  R1, A              ; active weight (peak-scaled)
        MOV  A, R0
        RL   A
        ADD  A, #(XR_AGES & 0xFF)
        MOV  DPL, A
        MOV  DPH, #(XR_AGES >> 8)
        MOV  A, R1
        JZ   rr_koff
        MOVX A, @DPTR
        MOV  R2, A
        INC  DPTR
        MOVX A, @DPTR
        MOV  R3, A              ; stored activeSince+1 (FFFF = inactive)
        ; stored == FFFF -> newly active; set activeSince = i*step (fill) or anim_t (leg)
        MOV  A, R2
        CJNE A, #0xFF, rr_old
        MOV  A, R3
        CJNE A, #0xFF, rr_old
        MOV  A, R6
        JNZ  rr_new_leg
        MOV  A, R0
        MOV  B, #CFG_FILL_STEP
        MUL  AB
        MOV  R2, A
        MOV  R3, B
        MOV  A, R2
        ADD  A, #1
        MOV  R2, A
        MOV  A, R3
        ADDC A, #0
        MOV  R3, A              ; stored = since+1
        SJMP rr_store_since
rr_new_leg:
        MOV  A, R4
        ADD  A, #1
        MOV  R2, A
        MOV  A, R5
        ADDC A, #0
        MOV  R3, A              ; stored = anim_t+1
rr_store_since:
        MOV  A, R0
        RL   A
        ADD  A, #(XR_AGES & 0xFF)
        MOV  DPL, A
        MOV  DPH, #(XR_AGES >> 8)
        MOV  A, R2
        MOVX @DPTR, A
        INC  DPTR
        MOV  A, R3
        MOVX @DPTR, A
rr_old:
        ; since = stored - 1 -> R2/R3
        MOV  A, R2
        CLR  C
        SUBB A, #1
        MOV  R2, A
        MOV  A, R3
        SUBB A, #0
        MOV  R3, A
        ; age = (anim_t - since) mod 65536
        MOV  A, R4
        CLR  C
        SUBB A, R2
        MOV  R2, A
        MOV  A, R5
        SUBB A, R3
        MOV  R3, A
        ; clamp age to CFG_INHALE_TOTAL
        CLR  C
        MOV  A, R2
        SUBB A, #(CFG_INHALE_TOTAL & 0xFF)
        MOV  A, R3
        SUBB A, #(CFG_INHALE_TOTAL >> 8)
        JC   rr_ageok
        MOV  R2, #(CFG_INHALE_TOTAL & 0xFF)
        MOV  R3, #(CFG_INHALE_TOTAL >> 8)
rr_ageok:
        ; N8 = INHALE_TBL[age]
        MOV  A, R2
        ADD  A, #(INHALE_TBL & 0xFF)
        MOV  DPL, A
        MOV  A, #(INHALE_TBL >> 8)
        ADDC A, R3
        MOV  DPH, A
        CLR  A
        MOVC A, @A+DPTR
        MOV  B, A
        MOV  A, R1
        MUL  AB
        ADD  A, #0x80
        MOV  A, B
        ADDC A, #0
        MOV  R7, A
        MOV  A, R0
        ADD  A, #(XR_LEVELS & 0xFF)
        MOV  DPL, A
        MOV  DPH, #(XR_LEVELS >> 8)
        MOV  A, R7
        MOVX @DPTR, A
        SJMP rr_knext
rr_koff:
        MOV  A, R0
        RL   A
        ADD  A, #(XR_AGES & 0xFF)
        MOV  DPL, A
        MOV  DPH, #(XR_AGES >> 8)
        MOV  A, #0xFF
        MOVX @DPTR, A
        INC  DPTR
        MOVX @DPTR, A
rr_knext:
        INC  R0
        CJNE R0, #12, rr_loopback
        RET
rr_loopback:
        LJMP rr_kloop

code_end:

; ---- generated constants + lookup tables at 0x6000 ----
        INCLUDE "tables.inc"
