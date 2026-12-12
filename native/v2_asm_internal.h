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
};

struct AllowlistRule {
    std::string a_upper;
    std::string b_upper;
    double max_vol_mm3 = 1e18;
    std::string reason;
};

// Implemented in v2_assemble.cpp
std::string to_upper_ascii(const std::string &s);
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
                                         double &out_min_clearance_mm);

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

} // namespace asm_detail
} // namespace creov2
