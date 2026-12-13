#pragma once
// v2_asm_internal.h - Shared internal declarations between v2_assemble.cpp and v2_kinematics.cpp.
#include "v2_context.h"
#include <ProAsmcomp.h>
#include <ProAsmcomppath.h>
#include <ProFit.h>

#include <map>
#include <string>
#include <vector>

namespace creov2 {
namespace asm_detail {

struct LeafInstance {
    std::string instance_name;
    std::string model_name;
    std::string model_type;
    ProMdl mdl = nullptr;
    std::vector<int> comp_id_path;
    ProMatrix world_trf = {};
    double world_bbox_min[3] = {0, 0, 0};
    double world_bbox_max[3] = {0, 0, 0};
    bool bbox_valid = false;
};

struct WalkCtx {
    ProSolid root_asm = nullptr;
    double root_mm_scale = 1.0;
    std::vector<int> cur_path;
    std::vector<LeafInstance> *leaves = nullptr;
    std::map<std::string, int> *bom_counts = nullptr;
    std::map<std::string, std::string> *bom_types = nullptr;
    std::map<std::string, std::vector<int>> *alias_paths = nullptr;
    std::string cur_prefix;
    bool collect_geom = true;
};

struct AllowlistRule {
    std::string a_upper;
    std::string b_upper;
    double max_vol_mm3 = 0.15;
    std::string reason;
};

// Lightweight RAII window context guard so ProFitGlobalinterferenceCompute / ProFitInterferenceCompute
// never suffer silent misses when a prior v2_render call switched/closed GUI windows.
struct ScopedAsmFitWindow {
    int win_id = -1;
    int prev_win = -1;
    bool created_new = false;
    bool switched = false;

    void ensure(ProMdl asm_mdl) {
        if (!asm_mdl)
            return;
        prev_win = -1;
        ProWindowCurrentGet(&prev_win);
        int existing = -1;
        if (ProMdlWindowGet(asm_mdl, &existing) == PRO_TK_NO_ERROR && existing >= 0) {
            win_id = existing;
            created_new = false;
            if (existing != prev_win) {
                if (ProWindowCurrentSet(existing) == PRO_TK_NO_ERROR) {
                    ProWindowActivate(existing);
                    switched = true;
                }
            }
            return;
        }
        ProMdlName mn = {};
        if (ProMdlMdlnameGet(asm_mdl, mn) != PRO_TK_NO_ERROR || !mn[0])
            return;
        int new_wid = -1;
        if (ProObjectwindowMdlnameCreate(mn, PRO_ASSEMBLY, &new_wid) == PRO_TK_NO_ERROR &&
            new_wid >= 0) {
            win_id = new_wid;
            created_new = (new_wid != prev_win);
            switched = true;
            ProWindowCurrentSet(win_id);
            ProMdlDisplay(asm_mdl);
            ProWindowActivate(win_id);
        }
    }

    void release() {
        const int closed_id = win_id;
        if (created_new && win_id >= 0 && win_id != prev_win) {
            ProWindowDelete(win_id);
            win_id = -1;
            created_new = false;
        }
        if (switched && prev_win >= 0 && prev_win != closed_id) {
            ProWindowCurrentSet(prev_win);
            ProWindowActivate(prev_win);
        }
        switched = false;
        prev_win = -1;
        win_id = -1;
    }

    ~ScopedAsmFitWindow() {
        release();
    }
};

// Implemented in v2_assemble.cpp
std::string to_upper_ascii(const std::string &s);
double get_asm_mm_scale(DaemonSessionState &session, ProMdl mdl);
void set_identity_matrix(ProMatrix m);
void walk_assembly_recursive(WalkCtx &wctx, ProMdl cur_asm, const std::string &prefix);
int find_datum_plane_sid(ProMdl mdl, const std::string &spec);
bool resolve_asm_component_target(ProSolid root_asm, const J &cdef,
                                  const std::map<std::string, std::vector<int>> &alias_paths,
                                  ProMdl &out_mdl, std::vector<int> &out_path,
                                  std::string &out_err);
ProError resolve_constraint_selection(DaemonSessionState &session, ProSolid root_asm,
                                      ProMdl target_mdl, const std::vector<int> &comp_path_ids,
                                      const J &ref_spec, ProSelection &out_sel,
                                      ProDatumside &out_side, std::string &out_err);
std::vector<AllowlistRule> parse_allowlist(const J &req);
void evaluate_interference_and_clearance(ProMdl asm_mdl, double mm_scale,
                                         const std::vector<LeafInstance> &leaves,
                                         const std::vector<AllowlistRule> &allow_rules,
                                         bool check_interf, bool compute_clr,
                                         J &out_interference, J &out_clearances,
                                         double &out_min_clearance_mm,
                                         double clearance_max_dist_mm = 10.0);

// Implemented in v2_kinematics.cpp
ProError apply_kinematic_joint(DaemonSessionState &session, ProSolid asm_solid, ProMdl child_mdl,
                               ProAsmcomp &comp, const J &joint_spec, double mm_scale,
                               const std::map<std::string, std::vector<int>> &alias_paths,
                               std::string &out_err);

bool execute_snapshot_action(ProMdl asm_mdl, const J &act, double mm_scale,
                             const std::map<std::string, std::vector<int>> &alias_paths,
                             J &out_snapshot_names, std::string &out_err);

bool execute_kinematic_sweep(DaemonSessionState &session, ProMdl asm_mdl, double mm_scale,
                             const J &sweep_spec, const std::vector<AllowlistRule> &allow_rules,
                             const std::map<std::string, std::vector<int>> &alias_paths,
                             J &out_sweep_report, J &out_snapshots_created, std::string &out_err);

bool execute_transform_sequence(DaemonSessionState &session, ProMdl asm_mdl, double mm_scale,
                                const J &seq_spec, const std::vector<AllowlistRule> &allow_rules,
                                const std::map<std::string, std::vector<int>> &alias_paths,
                                J &out_report, std::string &out_err);

} // namespace asm_detail
} // namespace creov2
