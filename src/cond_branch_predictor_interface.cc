/*
  Copyright (C) ARM Limited 2008-2025  All rights reserved.

  All rights reserved.

  Redistribution and use in source and binary forms, with or without modification, are permitted provided that the following conditions are met:

  1. Redistributions of source code must retain the above copyright notice, this list of conditions and the following disclaimer.

  2. Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following disclaimer in the documentation and/or other materials provided with the distribution.

  3. Neither the name of the copyright holder nor the names of its contributors may be used to endorse or promote products derived from this software without specific prior written permission.

  THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
*/

// Pure-TAGE + TM + selector integration, single architecture P3c_sweet7b__sel_m2.
//
// Two build modes, chosen at compile time:
//   TAGE_TM_CLOSED_LOOP = 1  -> ./cbp        returns the selector's final
//                               direction (the loop is closed: the simulator
//                               scores what this predictor decided)
//   TAGE_TM_CLOSED_LOOP = 0  -> ./cbp_shadow returns Pure-TAGE, while the TM
//                               and selector keep running and scoring on the
//                               same branch stream (bit-exact reference mode)
#include <unordered_map>
#include "lib/sim_common_structs.h"

#include "tage_tm_predictor.h"
#include "cbp2016_tage_sc_l_8kb.h"

#include <cassert>

#ifndef TAGE_TM_CLOSED_LOOP
#define TAGE_TM_CLOSED_LOOP 1
#endif

static TageTMPredictor tage_tm_predictor;
static uint64_t total_instructions = 0;

uint64_t get_unique_inst_id(uint64_t seq_no, uint8_t piece)
{
    assert(piece < 16);

    return
        (seq_no << 4) |
        (piece & 0x000F);
}

void beginCondDirPredictor()
{
    cbp2016_tage_sc_l_8kb.setup();
    tage_tm_predictor.init();

    total_instructions = 0;
}

void notify_instr_fetch(uint64_t seq_no, uint8_t piece, uint64_t pc, const uint64_t fetch_cycle)
{
    (void)seq_no;
    (void)pc;
    (void)fetch_cycle;
    if (piece == 0) {
        total_instructions++;
    }
}

bool get_cond_dir_prediction(uint64_t seq_no, uint8_t piece, uint64_t pc, const uint64_t pred_cycle)
{
    (void)pred_cycle;

    // 1. Pure-TAGE front end (SC and LOOPPREDICTOR disabled in cbp2016_tage_sc_l_8kb.h)
    const bool tage_prediction = cbp2016_tage_sc_l_8kb.predict(seq_no, piece, pc);
    const TageRegime tage_regime = cbp2016_tage_sc_l_8kb.get_last_regime();
    assert(tage_regime.tage_pred == tage_prediction);

    const uint64_t prediction_id = get_unique_inst_id(seq_no, piece);

    // 2. TM observation + selector arbitration (also runs in shadow mode)
    const bool final_prediction = tage_tm_predictor.predict(prediction_id, pc, tage_regime);

#if TAGE_TM_CLOSED_LOOP
    return final_prediction;
#else
    (void)final_prediction;
    return tage_prediction;
#endif
}

void spec_update(uint64_t seq_no, uint8_t piece, uint64_t pc, InstClass inst_class, const bool resolve_dir, const bool pred_dir, const uint64_t next_pc)
{
    assert(is_br(inst_class));
    int br_type = 0;
    switch (inst_class)
    {
        case InstClass::condBranchInstClass:
            br_type = 1;
            break;
        case InstClass::uncondDirectBranchInstClass:
            br_type = 0;
            break;
        case InstClass::uncondIndirectBranchInstClass:
            br_type = 2;
            break;
        case InstClass::callDirectInstClass:
            br_type = 0;
            break;
        case InstClass::callIndirectInstClass:
            br_type = 2;
            break;
        case InstClass::ReturnInstClass:
            br_type = 2;
            break;
        default:
            assert(false);
    }

    if (inst_class == InstClass::condBranchInstClass)
    {
        cbp2016_tage_sc_l_8kb.history_update(seq_no, piece, pc, br_type, pred_dir, resolve_dir, next_pc);
    }
    else
    {
        cbp2016_tage_sc_l_8kb.TrackOtherInst(pc, br_type, pred_dir, resolve_dir, next_pc);
    }
}

void notify_instr_decode(uint64_t seq_no, uint8_t piece, uint64_t pc, const DecodeInfo& _decode_info, const uint64_t decode_cycle)
{
    (void)seq_no; (void)piece; (void)pc; (void)_decode_info; (void)decode_cycle;
}

void notify_agen_complete(uint64_t seq_no, uint8_t piece, uint64_t pc, const DecodeInfo& _decode_info, const uint64_t mem_va, const uint64_t mem_sz, const uint64_t agen_cycle)
{
    (void)seq_no; (void)piece; (void)pc; (void)_decode_info; (void)mem_va; (void)mem_sz; (void)agen_cycle;
}

void notify_instr_execute_resolve(uint64_t seq_no, uint8_t piece, uint64_t pc, const bool pred_dir, const ExecuteInfo& _exec_info, const uint64_t execute_cycle)
{
    (void)execute_cycle;
    const bool is_branch = is_br(_exec_info.dec_info.insn_class);
    if (is_branch)
    {
        if (is_cond_br(_exec_info.dec_info.insn_class))
        {
            const bool _resolve_dir = _exec_info.taken.value();
            const uint64_t _next_pc = _exec_info.next_pc;
            const uint64_t prediction_id = get_unique_inst_id(seq_no, piece);

            cbp2016_tage_sc_l_8kb.update(seq_no, piece, pc, _resolve_dir, pred_dir, _next_pc);
            tage_tm_predictor.resolved_update(prediction_id, _resolve_dir);
        }
        else
        {
            assert(pred_dir);
        }
    }
}

void notify_instr_commit(uint64_t seq_no, uint8_t piece, uint64_t pc, const bool pred_dir, const ExecuteInfo& _exec_info, const uint64_t commit_cycle)
{
    (void)seq_no; (void)piece; (void)pc; (void)_exec_info; (void)commit_cycle;
}

void endCondDirPredictor()
{
    tage_tm_predictor.print_stats(total_instructions);
    cbp2016_tage_sc_l_8kb.terminate();
}
