// v2_assemble.cpp - Phase 2 multi-level nested assembly engine (v2_assemble):
//   - True-name shared ProMdl reuse (permanently abolishes legacy c_<job16>_<n> renaming!)
//   - Multi-level nested sub-assemblies via ProAsmcomppathInit (depth <= 32) & ProAsmcomppathTrfGet
//   - Constraints: default (PRO_ASM_DEF_PLACEMENT), csys, mate/mate_offset, align/align_offset, fix, transform
//   - Three-tier interference engine (FAIL / PASS_WITH_INTENT / PASS) + ProFitClearanceCompute
//   - Full world transform_4x4 & world_bbox_mm export for mating_pairs coaxiality verification (<0.01mm).
#include "pch.h"
#include "v2_asm_internal.h"
#include <ProCsys.h>

#include <cmath>
#include <filesystem>
#include <map>
#include <set>

namespace creov2 {
namespace asm_detail {

constexpr double kDegToRad = 3.14159265358979323846 / 180.0;

std::string to_upper_ascii(const std::string &in) {
    std::string s = in;
    std::transform(s.begin(), s.end(), s.begin(),
                   [](unsigned char c) { return static_cast<char>(std::toupper(c)); });
    return s;
}

std::string strip_model_ext(std::string s) {
    s = to_upper_ascii(std::move(s));
    size_t slash = s.find_last_of("\\/");
    if (slash != std::string::npos)
        s = s.substr(slash + 1);
    // Strip trailing .<digits> Creo version
    size_t dot = s.rfind('.');
    if (dot != std::string::npos && dot + 1 < s.size()) {
        bool digits = true;
        for (size_t i = dot + 1; i < s.size(); ++i)
            if (s[i] < '0' || s[i] > '9')
                digits = false;
        if (digits)
            s = s.substr(0, dot);
    }
    if (s.size() >= 4 && (s.substr(s.size() - 4) == ".PRT" || s.substr(s.size() - 4) == ".ASM"))
        s = s.substr(0, s.size() - 4);
    return s;
}

std::wstring asm_template_path(const J &req) {
    namespace fs = std::filesystem;
    if (req.contains("template_path") && req["template_path"].is_string()) {
        std::wstring tp = wide(req["template_path"].get<std::string>());
        if (fs::is_regular_file(tp))
            return tp;
    }
    const wchar_t *fallback =
        L"F:\\creo12\\Creo 12.4.0.0\\Common Files\\templates\\mmns_asm_design_abs.asm";
    if (fs::is_regular_file(fallback))
        return fallback;
    return L"";
}

double get_asm_mm_scale(DaemonSessionState &session, ProMdl mdl) {
    auto it = session.mm_scale_cache.find(mdl);
    if (it != session.mm_scale_cache.end() && it->second > 0.0)
        return it->second;
    InspectionLengthUnits lu = inspect_length_units(mdl);
    double s = 1.0;
    if (lu.length.name == L"cm")
        s = 10.0;
    else if (lu.length.name == L"m")
        s = 1000.0;
    else if (lu.length.name == L"in" || lu.length.name == L"inch")
        s = 25.4;
    else if (lu.length.name == L"ft")
        s = 304.8;
    session.mm_scale_cache[mdl] = s;
    return s;
}

void set_identity_matrix(ProMatrix m) {
    memset(m, 0, sizeof(ProMatrix));
    m[0][0] = m[1][1] = m[2][2] = m[3][3] = 1.0;
}

// Build rigid-body transform matrix (Creo row-vector convention: translation in row 3).
void build_transform_matrix(const J &trf_json, double mm_scale, ProMatrix out) {
    set_identity_matrix(out);
    if (!trf_json.is_object())
        return;
    double rx = 0.0, ry = 0.0, rz = 0.0;
    if (trf_json.contains("rotation_deg") && trf_json["rotation_deg"].is_array() &&
        trf_json["rotation_deg"].size() == 3) {
        rx = trf_json["rotation_deg"][0].get<double>() * kDegToRad;
        ry = trf_json["rotation_deg"][1].get<double>() * kDegToRad;
        rz = trf_json["rotation_deg"][2].get<double>() * kDegToRad;
    }
    const double cx = std::cos(rx), sx = std::sin(rx);
    const double cy = std::cos(ry), sy = std::sin(ry);
    const double cz = std::cos(rz), sz = std::sin(rz);
    // R = Rz * Ry * Rx in column convention -> transpose for Creo row-vector convention (p_out = p_in * M)
    double r[3][3] = {
        {cz * cy, cz * sy * sx - sz * cx, cz * sy * cx + sz * sx},
        {sz * cy, sz * sy * sx + cz * cx, sz * sy * cx - cz * sx},
        {-sy, cy * sx, cy * cx},
    };
    for (int i = 0; i < 3; ++i)
        for (int j = 0; j < 3; ++j)
            out[i][j] = r[j][i];

    if (trf_json.contains("translation") && trf_json["translation"].is_array() &&
        trf_json["translation"].size() == 3) {
        out[3][0] = trf_json["translation"][0].get<double>() / mm_scale;
        out[3][1] = trf_json["translation"][1].get<double>() / mm_scale;
        out[3][2] = trf_json["translation"][2].get<double>() / mm_scale;
    }
}

ProError walk_comp_cb(ProFeature *f, ProError st, ProAppData data) {
    if (st != PRO_TK_NO_ERROR)
        return PRO_TK_NO_ERROR;
    auto *wctx = static_cast<WalkCtx *>(data);
    ProFeattype ft = PRO_FEAT_FIRST_FEAT;
    ProFeatStatus fs = PRO_FEAT_INVALID;
    if (ProFeatureTypeGet(f, &ft) != PRO_TK_NO_ERROR || ft != PRO_FEAT_COMPONENT)
        return PRO_TK_NO_ERROR;
    if (ProFeatureStatusGet(f, &fs) != PRO_TK_NO_ERROR || fs != PRO_FEAT_ACTIVE)
        return PRO_TK_NO_ERROR;

    ProAsmcomp comp = *f;
    ProMdl child = nullptr;
    if (ProAsmcompMdlGet(&comp, &child) != PRO_TK_NO_ERROR || !child)
        return PRO_TK_NO_ERROR;

    ProMdlType ctype = PRO_MDL_PART;
    ProMdlTypeGet(child, &ctype);
    ProMdlName cmn = {};
    ProMdlMdlnameGet(child, cmn);
    std::string mname = utf8(cmn);

    ProName fname = {};
    std::string inst_name;
    if (ProModelitemNameGet(f, fname) == PRO_TK_NO_ERROR && fname[0])
        inst_name = utf8(fname);
    if (inst_name.empty())
        inst_name = mname + "#" + std::to_string(f->id);

    if (wctx->cur_path.size() >= PRO_MAX_ASSEM_LEVEL)
        return PRO_TK_NO_ERROR;
    wctx->cur_path.push_back(f->id);

    // Register instance path under both local alias and qualified path
    (*wctx->alias_paths)[to_upper_ascii(inst_name)] = wctx->cur_path;
    (*wctx->alias_paths)[to_upper_ascii(mname)] = wctx->cur_path;

    if (ctype == PRO_MDL_ASSEMBLY) {
        walk_assembly_recursive(*wctx, child, inst_name + "/");
    } else {
        LeafInstance leaf;
        leaf.instance_name = inst_name;
        leaf.model_name = mname;
        leaf.model_type = (ctype == PRO_MDL_PART) ? "part" : "other";
        leaf.mdl = child;
        leaf.comp_id_path = wctx->cur_path;

        ProIdTable id_tab = {};
        for (size_t i = 0; i < wctx->cur_path.size() && i < PRO_MAX_ASSEM_LEVEL; ++i)
            id_tab[i] = wctx->cur_path[i];
        ProAsmcomppath cpath = {};
        set_identity_matrix(leaf.world_trf);
        if (ProAsmcomppathInit(wctx->root_asm, id_tab, static_cast<int>(wctx->cur_path.size()),
                               &cpath) == PRO_TK_NO_ERROR) {
            ProAsmcomppathTrfGet(&cpath, PRO_B_TRUE, leaf.world_trf);
        }

        // Compute world bounding box by transforming the 8 local active-geometry outline corners
        Pro3dPnt box[2] = {};
        if (compute_solid_geom_outline(child, box)) {
            Aabb3 wb;
            for (int ix = 0; ix < 2; ++ix) {
                for (int iy = 0; iy < 2; ++iy) {
                    for (int iz = 0; iz < 2; ++iz) {
                        ProVector lp = {box[ix][0], box[iy][1], box[iz][2]};
                        ProVector wp = {};
                        ProPntTrfEval(lp, leaf.world_trf, wp);
                        wb.expand(wp[0] * wctx->root_mm_scale, wp[1] * wctx->root_mm_scale,
                                  wp[2] * wctx->root_mm_scale);
                    }
                }
            }
            if (wb.valid()) {
                for (int k = 0; k < 3; ++k) {
                    leaf.world_bbox_min[k] = wb.lo[k];
                    leaf.world_bbox_max[k] = wb.hi[k];
                }
                leaf.bbox_valid = true;
            }
        }

        (*wctx->bom_counts)[mname]++;
        (*wctx->bom_types)[mname] = leaf.model_type;
        wctx->leaves->push_back(std::move(leaf));
    }

    wctx->cur_path.pop_back();
    return PRO_TK_NO_ERROR;
}

void walk_assembly_recursive(WalkCtx &wctx, ProMdl cur_asm, const std::string &prefix) {
    (void)prefix;
    ProSolidFeatVisit(static_cast<ProSolid>(cur_asm), walk_comp_cb, nullptr, &wctx);
}

// Find a coordinate system (PRO_CSYS) item inside `mdl` by optional name (default: first active CSYS).
struct CsysFinder {
    std::string want_upper;
    int geom_id = -1;
};

ProError find_csys_geom_cb(ProGeomitem *gi, ProError st, ProAppData d) {
    if (st == PRO_TK_NO_ERROR && gi->type == PRO_CSYS) {
        *static_cast<int *>(d) = gi->id;
        return PRO_TK_USER_ABORT;
    }
    return PRO_TK_NO_ERROR;
}

ProError find_csys_feat_cb(ProFeature *f, ProError st, ProAppData data) {
    if (st != PRO_TK_NO_ERROR)
        return PRO_TK_NO_ERROR;
    auto *cf = static_cast<CsysFinder *>(data);
    ProFeattype ft = PRO_FEAT_FIRST_FEAT;
    ProFeatStatus fs = PRO_FEAT_INVALID;
    if (ProFeatureTypeGet(f, &ft) != PRO_TK_NO_ERROR || ft != PRO_FEAT_CSYS ||
        ProFeatureStatusGet(f, &fs) != PRO_TK_NO_ERROR || fs != PRO_FEAT_ACTIVE)
        return PRO_TK_NO_ERROR;
    if (!cf->want_upper.empty()) {
        ProName fn = {};
        std::string nm;
        if (ProModelitemNameGet(f, fn) == PRO_TK_NO_ERROR)
            nm = to_upper_ascii(utf8(fn));
        if (nm != cf->want_upper)
            return PRO_TK_NO_ERROR;
    }
    int gid = -1;
    ProFeatureGeomitemVisit(f, PRO_CSYS, find_csys_geom_cb, nullptr, &gid);
    if (gid >= 0) {
        cf->geom_id = gid;
        return PRO_TK_USER_ABORT;
    }
    return PRO_TK_NO_ERROR;
}

int find_csys_id(ProMdl mdl, const std::string &name_opt = "") {
    CsysFinder cf;
    cf.want_upper = to_upper_ascii(name_opt);
    ProSolidFeatVisit(static_cast<ProSolid>(mdl), find_csys_feat_cb, nullptr, &cf);
    if (cf.geom_id < 0 && !name_opt.empty()) {
        cf.want_upper.clear();
        ProSolidFeatVisit(static_cast<ProSolid>(mdl), find_csys_feat_cb, nullptr, &cf);
    }
    return cf.geom_id;
}

// Find a datum plane surface ID in `mdl` by axis ("x"|"y"|"z") or plane name ("YZ"|"XZ"|"XY"|"RIGHT"|"TOP"|"FRONT").
struct PlaneFinder {
    ProMdl mdl = nullptr;
    int axis = -1;
    std::string want_name_upper;
    int surf_id = -1;
};

ProError find_plane_geom_cb(ProGeomitem *gi, ProError st, ProAppData d) {
    if (st == PRO_TK_NO_ERROR && gi->type == PRO_SURFACE) {
        *static_cast<int *>(d) = gi->id;
        return PRO_TK_USER_ABORT;
    }
    return PRO_TK_NO_ERROR;
}

ProError find_plane_feat_cb(ProFeature *f, ProError st, ProAppData data) {
    if (st != PRO_TK_NO_ERROR)
        return PRO_TK_NO_ERROR;
    auto *pf = static_cast<PlaneFinder *>(data);
    ProFeattype ft = PRO_FEAT_FIRST_FEAT;
    ProFeatStatus fs = PRO_FEAT_INVALID;
    if (ProFeatureTypeGet(f, &ft) != PRO_TK_NO_ERROR || ft != PRO_FEAT_DATUM ||
        ProFeatureStatusGet(f, &fs) != PRO_TK_NO_ERROR || fs != PRO_FEAT_ACTIVE)
        return PRO_TK_NO_ERROR;
    if (!pf->want_name_upper.empty()) {
        ProName fn = {};
        if (ProModelitemNameGet(f, fn) == PRO_TK_NO_ERROR &&
            to_upper_ascii(utf8(fn)) == pf->want_name_upper) {
            int sid = -1;
            ProFeatureGeomitemVisit(f, PRO_SURFACE, find_plane_geom_cb, nullptr, &sid);
            if (sid >= 0) {
                pf->surf_id = sid;
                return PRO_TK_USER_ABORT;
            }
        }
    }
    if (pf->axis >= 0) {
        int sid = -1;
        ProFeatureGeomitemVisit(f, PRO_SURFACE, find_plane_geom_cb, nullptr, &sid);
        if (sid >= 0) {
            ProSurface srf = nullptr;
            if (ProSurfaceInit(static_cast<ProSolid>(pf->mdl), sid, &srf) == PRO_TK_NO_ERROR &&
                srf) {
                ProGeomitemdata *gd = nullptr;
                if (ProSurfaceDataGet(srf, &gd) == PRO_TK_NO_ERROR && gd &&
                    gd->data.p_surface_data &&
                    gd->data.p_surface_data->type == PRO_SRF_PLANE) {
                    const auto &pl = gd->data.p_surface_data->srf_shape.plane;
                    if (std::fabs(pl.e3[pf->axis]) > 0.999) {
                        pf->surf_id = sid;
                        ProGeomitemdataFree(&gd);
                        return PRO_TK_USER_ABORT;
                    }
                }
                if (gd)
                    ProGeomitemdataFree(&gd);
            }
        }
    }
    return PRO_TK_NO_ERROR;
}

int find_datum_plane_sid(ProMdl mdl, const std::string &spec) {
    PlaneFinder pf;
    pf.mdl = mdl;
    std::string up = to_upper_ascii(spec);
    if (up == "X" || up == "YZ" || up == "RIGHT" || up == "ASM_RIGHT")
        pf.axis = 0;
    else if (up == "Y" || up == "XZ" || up == "TOP" || up == "ASM_TOP")
        pf.axis = 1;
    else if (up == "Z" || up == "XY" || up == "FRONT" || up == "ASM_FRONT")
        pf.axis = 2;
    pf.want_name_upper = up;
    ProSolidFeatVisit(static_cast<ProSolid>(mdl), find_plane_feat_cb, nullptr, &pf);
    return pf.surf_id;
}

// Find a datum axis (PRO_AXIS) in `mdl` by feature/axis name or cylinder surface Selector v2.
struct AxisFinder {
    std::string want_upper;
    int geom_id = -1;
};

ProError find_axis_geom_cb(ProGeomitem *gi, ProError st, ProAppData d) {
    if (st == PRO_TK_NO_ERROR && gi->type == PRO_AXIS) {
        *static_cast<int *>(d) = gi->id;
        return PRO_TK_USER_ABORT;
    }
    return PRO_TK_NO_ERROR;
}

ProError find_axis_feat_cb(ProFeature *f, ProError st, ProAppData data) {
    if (st != PRO_TK_NO_ERROR)
        return PRO_TK_NO_ERROR;
    auto *af = static_cast<AxisFinder *>(data);
    ProFeatStatus fs = PRO_FEAT_INVALID;
    if (ProFeatureStatusGet(f, &fs) != PRO_TK_NO_ERROR || fs != PRO_FEAT_ACTIVE)
        return PRO_TK_NO_ERROR;
    if (!af->want_upper.empty()) {
        ProName fn = {};
        if (ProModelitemNameGet(f, fn) != PRO_TK_NO_ERROR ||
            to_upper_ascii(utf8(fn)) != af->want_upper)
            return PRO_TK_NO_ERROR;
    }
    int gid = -1;
    ProFeatureGeomitemVisit(f, PRO_AXIS, find_axis_geom_cb, nullptr, &gid);
    if (gid >= 0) {
        af->geom_id = gid;
        return PRO_TK_USER_ABORT;
    }
    return PRO_TK_NO_ERROR;
}

// Resolve a constraint reference (Selector v2, datum_plane, csys, axis, or surface ID) in `target_mdl`.
// If `comp_path_opt` is non-empty, allocates ProSelection with full multi-level ProAsmcomppathInit!
ProError resolve_constraint_selection(DaemonSessionState &session, ProSolid root_asm,
                                      ProMdl target_mdl, const std::vector<int> &comp_path_ids,
                                      const J &ref_spec, ProSelection &out_sel,
                                      ProDatumside &out_side, std::string &out_err) {
    out_sel = nullptr;
    out_side = PRO_DATUM_SIDE_NONE;
    ProModelitem mi = {};

    auto make_sel = [&]() -> ProError {
        ProIdTable id_tab = {};
        int depth = static_cast<int>(
            std::min<size_t>(comp_path_ids.size(), PRO_MAX_ASSEM_LEVEL));
        for (int i = 0; i < depth; ++i)
            id_tab[i] = comp_path_ids[static_cast<size_t>(i)];
        ProAsmcomppath cpath = {};
        ProError perr = ProAsmcomppathInit(root_asm, id_tab, depth, &cpath);
        if (perr != PRO_TK_NO_ERROR)
            return perr;
        return ProSelectionAlloc(&cpath, &mi, &out_sel);
    };

    if (ref_spec.is_string()) {
        std::string s = ref_spec.get<std::string>();
        int sid = find_datum_plane_sid(target_mdl, s);
        if (sid >= 0) {
            ProModelitemInit(target_mdl, sid, PRO_SURFACE, &mi);
            out_side = PRO_DATUM_SIDE_YELLOW;
            return make_sel();
        }
        int cid = find_csys_id(target_mdl, s);
        if (cid >= 0) {
            ProModelitemInit(target_mdl, cid, PRO_CSYS, &mi);
            return make_sel();
        }
        out_err = "Could not resolve string constraint reference: " + s;
        return PRO_TK_E_NOT_FOUND;
    }

    if (!ref_spec.is_object()) {
        out_err = "Constraint reference must be a string or JSON object.";
        return PRO_TK_BAD_INPUTS;
    }

    if (ref_spec.contains("side") && ref_spec["side"].is_string()) {
        std::string ss = to_upper_ascii(ref_spec["side"].get<std::string>());
        if (ss == "YELLOW")
            out_side = PRO_DATUM_SIDE_YELLOW;
        else if (ss == "RED")
            out_side = PRO_DATUM_SIDE_RED;
    }

    const std::string kind = ref_spec.value("kind", "");
    if (kind == "csys") {
        int cid = ref_spec.contains("id") && ref_spec["id"].is_number_integer()
                      ? ref_spec["id"].get<int>()
                      : find_csys_id(target_mdl, ref_spec.value("name", ""));
        if (cid < 0) {
            out_err = "CSYS reference not found in model.";
            return PRO_TK_E_NOT_FOUND;
        }
        ProModelitemInit(target_mdl, cid, PRO_CSYS, &mi);
        return make_sel();
    }
    if (kind == "datum_plane" || kind == "datum") {
        std::string ax = ref_spec.value("axis", ref_spec.value("plane", ref_spec.value("name", "XY")));
        int sid = ref_spec.contains("id") && ref_spec["id"].is_number_integer()
                      ? ref_spec["id"].get<int>()
                      : find_datum_plane_sid(target_mdl, ax);
        if (sid < 0) {
            out_err = "Datum plane reference not found: " + ax;
            return PRO_TK_E_NOT_FOUND;
        }
        ProModelitemInit(target_mdl, sid, PRO_SURFACE, &mi);
        if (out_side == PRO_DATUM_SIDE_NONE)
            out_side = PRO_DATUM_SIDE_YELLOW;
        return make_sel();
    }
    if (kind == "axis") {
        int aid = ref_spec.contains("id") && ref_spec["id"].is_number_integer()
                      ? ref_spec["id"].get<int>()
                      : -1;
        if (aid < 0) {
            AxisFinder af;
            af.want_upper = to_upper_ascii(ref_spec.value("name", ""));
            ProSolidFeatVisit(static_cast<ProSolid>(target_mdl), find_axis_feat_cb, nullptr, &af);
            aid = af.geom_id;
        }
        if (aid < 0) {
            out_err = "Axis reference not found in model.";
            return PRO_TK_E_NOT_FOUND;
        }
        ProModelitemInit(target_mdl, aid, PRO_AXIS, &mi);
        return make_sel();
    }
    if (kind == "surface" && ref_spec.contains("id") && ref_spec["id"].is_number_integer()) {
        ProModelitemInit(target_mdl, ref_spec["id"].get<int>(), PRO_SURFACE, &mi);
        if (out_side == PRO_DATUM_SIDE_NONE)
            out_side = PRO_DATUM_SIDE_YELLOW;
        return make_sel();
    }

    // Selector v2 object ({select: "face"|"datum", where: {...}})
    if (ref_spec.contains("select")) {
        std::string sk = ref_spec.value("select", "face");
        if (sk == "datum") {
            const J &w = ref_spec.contains("where") ? ref_spec["where"] : J::object();
            std::string ax = w.value("axis", w.value("name", "z"));
            int sid = find_datum_plane_sid(target_mdl, ax);
            if (sid < 0) {
                out_err = "Selector v2 datum plane not found: " + ax;
                return PRO_TK_E_NOT_FOUND;
            }
            ProModelitemInit(target_mdl, sid, PRO_SURFACE, &mi);
            if (out_side == PRO_DATUM_SIDE_NONE)
                out_side = PRO_DATUM_SIDE_YELLOW;
            return make_sel();
        }
        try {
            J resolved = resolve_selector_v2_public(session, target_mdl, ref_spec, "face");
            if (!resolved.is_array() || resolved.empty() || !resolved[0].contains("id")) {
                out_err = "Selector v2 returned no matching geometry in assembly constraint.";
                return PRO_TK_E_NOT_FOUND;
            }
            ProModelitemInit(target_mdl, resolved[0]["id"].get<int>(), PRO_SURFACE, &mi);
            if (out_side == PRO_DATUM_SIDE_NONE)
                out_side = PRO_DATUM_SIDE_YELLOW;
            return make_sel();
        } catch (const std::exception &ex) {
            out_err = ex.what();
            return PRO_TK_E_NOT_FOUND;
        }
    }

    out_err = "Unsupported constraint reference format.";
    return PRO_TK_BAD_INPUTS;
}

// Resolve `asm_comp` (instance alias, model name, or explicit int path array) to target ProMdl & path.
bool resolve_asm_component_target(ProSolid root_asm, const J &cdef,
                                  const std::map<std::string, std::vector<int>> &alias_paths,
                                  ProMdl &out_mdl, std::vector<int> &out_path,
                                  std::string &out_err) {
    out_mdl = root_asm;
    out_path.clear();
    if (!cdef.contains("asm_comp") || cdef["asm_comp"].is_null())
        return true;
    const J &ac = cdef["asm_comp"];
    if (ac.is_array()) {
        for (const auto &v : ac) {
            if (v.is_number_integer())
                out_path.push_back(v.get<int>());
        }
    } else if (ac.is_string()) {
        std::string key = to_upper_ascii(ac.get<std::string>());
        if (key.empty() || key == "ROOT" || key == "SELF")
            return true;
        auto it = alias_paths.find(key);
        if (it == alias_paths.end())
            it = alias_paths.find(strip_model_ext(key));
        if (it == alias_paths.end()) {
            out_err = "Assembly reference component not found: " + ac.get<std::string>();
            return false;
        }
        out_path = it->second;
    }
    if (out_path.empty())
        return true;

    ProIdTable id_tab = {};
    int depth = static_cast<int>(std::min<size_t>(out_path.size(), PRO_MAX_ASSEM_LEVEL));
    for (int i = 0; i < depth; ++i)
        id_tab[i] = out_path[static_cast<size_t>(i)];
    ProAsmcomppath cpath = {};
    if (ProAsmcomppathInit(root_asm, id_tab, depth, &cpath) != PRO_TK_NO_ERROR ||
        ProAsmcomppathMdlGet(&cpath, &out_mdl) != PRO_TK_NO_ERROR || !out_mdl) {
        out_err = "Failed to resolve nested ProAsmcomppath to component model.";
        return false;
    }
    return true;
}

std::vector<AllowlistRule> parse_allowlist(const J &req) {
    std::vector<AllowlistRule> rules;
    if (!req.contains("interference_allowlist") || !req["interference_allowlist"].is_array())
        return rules;
    for (const auto &item : req["interference_allowlist"]) {
        if (!item.is_object() || !item.contains("pair") || !item["pair"].is_array() ||
            item["pair"].size() != 2)
            continue;
        AllowlistRule r;
        r.a_upper = strip_model_ext(item["pair"][0].get<std::string>());
        r.b_upper = strip_model_ext(item["pair"][1].get<std::string>());
        if (item.contains("max_volume_mm3") && item["max_volume_mm3"].is_number())
            r.max_vol_mm3 = item["max_volume_mm3"].get<double>();
        r.reason = item.value("reason", "intentional_fit");
        rules.push_back(std::move(r));
    }
    return rules;
}

const AllowlistRule *match_allowlist(const std::vector<AllowlistRule> &rules,
                                     const std::string &m1, const std::string &inst1,
                                     const std::string &m2, const std::string &inst2,
                                     double vol_mm3) {
    std::string u_m1 = strip_model_ext(m1), u_i1 = strip_model_ext(inst1);
    std::string u_m2 = strip_model_ext(m2), u_i2 = strip_model_ext(inst2);
    auto match_one = [](const std::string &want, const std::string &m, const std::string &inst) {
        return want == "*" || want == m || want == inst;
    };
    for (const auto &r : rules) {
        bool fwd = match_one(r.a_upper, u_m1, u_i1) && match_one(r.b_upper, u_m2, u_i2);
        bool rev = match_one(r.a_upper, u_m2, u_i2) && match_one(r.b_upper, u_m1, u_i1);
        if ((fwd || rev) && vol_mm3 <= r.max_vol_mm3 + 1e-6)
            return &r;
    }
    return nullptr;
}

void evaluate_interference_and_clearance(ProMdl asm_mdl, double mm_scale,
                                         const std::vector<LeafInstance> &leaves,
                                         const std::vector<AllowlistRule> &allow_rules,
                                         bool check_interf, bool compute_clr,
                                         J &out_interference, J &out_clearances,
                                         double &out_min_clearance_mm) {
    out_interference = {{"verdict", "PASS"},
                        {"total_pairs", 0},
                        {"failed_pairs", 0},
                        {"allowed_pairs", 0},
                        {"items", J::array()}};
    out_clearances = J::array();
    out_min_clearance_mm = -1.0;
    if (leaves.size() < 2)
        return;

    std::map<std::vector<int>, size_t> path_to_leaf;
    for (size_t i = 0; i < leaves.size(); ++i)
        path_to_leaf[leaves[i].comp_id_path] = i;

    std::set<std::pair<size_t, size_t>> interfering_leaf_pairs;
    if (check_interf) {
        ProInterferenceInfo *info = nullptr;
        ProError ierr = ProFitGlobalinterferenceCompute(static_cast<ProAssembly>(asm_mdl),
                                                        PRO_FIT_PART, PRO_B_FALSE, PRO_B_FALSE,
                                                        PRO_B_TRUE, &info);
        if (ierr == PRO_TK_NO_ERROR && info) {
            int n = 0;
            ProArraySizeGet(reinterpret_cast<ProArray>(info), &n);
            int failed_pairs = 0, allowed_pairs = 0;
            J items = J::array();
            for (int i = 0; i < n; ++i) {
                ProInterferenceData idata = nullptr;
                ProError cerr = ProFitInterferenceCompute(info[i].part_1, info[i].part_2,
                                                          PRO_B_FALSE, PRO_B_FALSE, &idata);
                if (cerr != PRO_TK_NO_ERROR || !idata)
                    continue;
                double vol_native = 0.0;
                ProError verr = ProFitInterferencevolumeCompute(idata, &vol_native);
                ProInterferenceDataFree(idata);
                if (verr != PRO_TK_NO_ERROR)
                    continue;
                double vol_mm3 = vol_native * mm_scale * mm_scale * mm_scale;
                if (vol_mm3 <= 1e-5)
                    continue;

                auto extract_sel = [&](ProSelection sel, std::string &out_mname,
                                       std::string &out_inst, std::vector<int> &out_p,
                                       int &out_leaf_idx) {
                    out_leaf_idx = -1;
                    ProModelitem smi = {};
                    if (ProSelectionModelitemGet(sel, &smi) == PRO_TK_NO_ERROR && smi.owner) {
                        ProMdlName mn2 = {};
                        if (ProMdlMdlnameGet(smi.owner, mn2) == PRO_TK_NO_ERROR)
                            out_mname = utf8(mn2);
                    }
                    ProAsmcomppath cp = {};
                    if (ProSelectionAsmcomppathGet(sel, &cp) == PRO_TK_NO_ERROR) {
                        for (int k = 0; k < cp.table_num; ++k)
                            out_p.push_back(cp.comp_id_table[k]);
                        auto it = path_to_leaf.find(out_p);
                        if (it != path_to_leaf.end()) {
                            out_leaf_idx = static_cast<int>(it->second);
                            out_inst = leaves[it->second].instance_name;
                            if (out_mname.empty())
                                out_mname = leaves[it->second].model_name;
                        }
                    }
                    if (out_inst.empty())
                        out_inst = out_mname;
                };

                std::string m1, inst1, m2, inst2;
                std::vector<int> p1, p2;
                int li1 = -1, li2 = -1;
                extract_sel(info[i].part_1, m1, inst1, p1, li1);
                extract_sel(info[i].part_2, m2, inst2, p2, li2);
                if (li1 >= 0 && li2 >= 0) {
                    size_t a = static_cast<size_t>(std::min(li1, li2));
                    size_t b = static_cast<size_t>(std::max(li1, li2));
                    interfering_leaf_pairs.insert({a, b});
                }

                const AllowlistRule *hit =
                    match_allowlist(allow_rules, m1, inst1, m2, inst2, vol_mm3);
                std::string st_str = hit ? "PASS_WITH_INTENT" : "FAIL";
                if (hit)
                    allowed_pairs++;
                else
                    failed_pairs++;

                J ij = {
                    {"part_1", m1},
                    {"instance_1", inst1},
                    {"comp_path_1", p1},
                    {"part_2", m2},
                    {"instance_2", inst2},
                    {"comp_path_2", p2},
                    {"volume_mm3", std::round(vol_mm3 * 10000.0) / 10000.0},
                    {"status", st_str},
                };
                if (hit)
                    ij["allowlist_reason"] = hit->reason;
                items.push_back(std::move(ij));
            }
            ProInterferenceInfoProarrayFree(info);

            std::string verdict = failed_pairs > 0 ? "FAIL"
                                  : allowed_pairs > 0 ? "PASS_WITH_INTENT"
                                                      : "PASS";
            out_interference = {
                {"verdict", verdict},
                {"total_pairs", items.size()},
                {"failed_pairs", failed_pairs},
                {"allowed_pairs", allowed_pairs},
                {"items", std::move(items)},
            };
        }
    }

    if (compute_clr) {
        std::vector<ProSelection> leaf_sels(leaves.size(), nullptr);
        for (size_t i = 0; i < leaves.size(); ++i) {
            ProIdTable id_tab = {};
            int depth = static_cast<int>(
                std::min<size_t>(leaves[i].comp_id_path.size(), PRO_MAX_ASSEM_LEVEL));
            for (int k = 0; k < depth; ++k)
                id_tab[k] = leaves[i].comp_id_path[static_cast<size_t>(k)];
            ProAsmcomppath cpath = {};
            ProModelitem lmi = {};
            if (ProAsmcomppathInit(static_cast<ProSolid>(asm_mdl), id_tab, depth, &cpath) ==
                    PRO_TK_NO_ERROR &&
                ProMdlToModelitem(leaves[i].mdl, &lmi) == PRO_TK_NO_ERROR) {
                ProSelectionAlloc(&cpath, &lmi, &leaf_sels[i]);
            }
        }
        int computed = 0;
        double min_clr = 1e18;
        bool has_clr = false;
        for (size_t i = 0; i < leaves.size() && computed < 60; ++i) {
            if (!leaf_sels[i])
                continue;
            for (size_t j = i + 1; j < leaves.size() && computed < 60; ++j) {
                if (!leaf_sels[j] || interfering_leaf_pairs.count({i, j}))
                    continue;
                double dist = 0.0, proj = 0.0;
                ProBoolean is_int = PRO_B_FALSE;
                Pro3dPnt pnts[2] = {};
                ProError cerr = ProFitClearanceCompute(
                    leaf_sels[i], PRO_FIT_INCLUDE_NONE, leaf_sels[j], PRO_FIT_INCLUDE_NONE,
                    PRO_FIT_WHOLE_SURFACE, nullptr, PRO_B_FALSE, &dist, &proj, &is_int, pnts);
                if (cerr == PRO_TK_NO_ERROR && std::isfinite(dist)) {
                    double d_mm = dist * mm_scale;
                    if (d_mm < min_clr) {
                        min_clr = d_mm;
                        has_clr = true;
                    }
                    out_clearances.push_back({
                        {"part_1", leaves[i].model_name},
                        {"instance_1", leaves[i].instance_name},
                        {"part_2", leaves[j].model_name},
                        {"instance_2", leaves[j].instance_name},
                        {"clearance_mm", std::round(d_mm * 10000.0) / 10000.0},
                        {"is_interference", is_int == PRO_B_TRUE},
                        {"point_1",
                         {std::round(pnts[0][0] * mm_scale * 1e4) / 1e4,
                          std::round(pnts[0][1] * mm_scale * 1e4) / 1e4,
                          std::round(pnts[0][2] * mm_scale * 1e4) / 1e4}},
                        {"point_2",
                         {std::round(pnts[1][0] * mm_scale * 1e4) / 1e4,
                          std::round(pnts[1][1] * mm_scale * 1e4) / 1e4,
                          std::round(pnts[1][2] * mm_scale * 1e4) / 1e4}},
                    });
                    computed++;
                }
            }
        }
        if (has_clr)
            out_min_clearance_mm = min_clr;
        for (auto &s : leaf_sels)
            if (s)
                ProSelectionFree(&s);
    }
}

} // namespace asm_detail

// ============================================================================
// Command: v2_assemble
// ============================================================================
J handle_v2_assemble(JobContext &ctx, const J &req) {
    using namespace asm_detail;
    namespace fs = std::filesystem;
    const std::string target = req.value("target", "");
    const bool create_mode = req.value("create", false);
    const bool overwrite = req.value("overwrite", false);
    const bool do_save = req.value("save", true);
    const bool do_verify_reload = req.value("verify_reload", true);
    const bool check_interf = req.value("check_interference", true);
    const bool compute_clr = req.value("compute_clearance", true);
    const J actions = req.contains("actions") && req["actions"].is_array() ? req["actions"]
                                                                           : J::array();

    if (target.empty())
        return ctx.err("VALIDATION_ERROR", "target is required for v2_assemble");

    std::wstring raw_path, mname;
    ProMdlType mt = PRO_MDL_ASSEMBLY;
    DaemonSessionState::parse_target_spec(target, raw_path, mname, mt);
    if (mname.empty() || mname.size() >= PRO_MDLNAME_SIZE)
        return ctx.err("VALIDATION_ERROR", "Invalid assembly name (Creo 31-char limit): " + utf8(mname));

    fs::path target_p(raw_path);
    fs::path out_dir;
    fs::path req_work_dir;
    if (req.contains("work_dir") && req["work_dir"].is_string() &&
        !req["work_dir"].get<std::string>().empty()) {
        req_work_dir = fs::path(wide(req["work_dir"].get<std::string>()));
        target_p = target_p.is_absolute() ? target_p : (req_work_dir / target_p);
        out_dir = target_p.parent_path();
    } else {
        out_dir = target_p.has_parent_path() ? target_p.parent_path() : fs::current_path();
    }
    std::error_code ec;
    fs::create_directories(out_dir, ec);
    out_dir = fs::absolute(out_dir, ec);
    if (!req_work_dir.empty())
        req_work_dir = fs::absolute(req_work_dir, ec);

    ctx.set_stage("asm_open_or_create");
    ProMdlName mn = {};
    wcscpy_s(mn, PRO_MDLNAME_SIZE, mname.c_str());
    ProMdl asm_mdl = nullptr;
    bool in_session =
        (ProMdlnameInit(mn, PRO_MDLFILE_ASSEMBLY, &asm_mdl) == PRO_TK_NO_ERROR && asm_mdl);
    bool created_fresh = false;

    if (create_mode) {
        if (in_session) {
            if (!overwrite) {
                return ctx.err("VALIDATION_ERROR",
                               "Assembly '" + utf8(mname) +
                                   "' already exists in Creo session (create=true refuses overwrite).",
                               "asm_preflight");
            }
            ctx.session.forget_loaded(asm_mdl);
            int wid = -1;
            if (ProMdlWindowGet(asm_mdl, &wid) == PRO_TK_NO_ERROR && wid >= 0)
                ProWindowDelete(wid);
            ProMdlErase(asm_mdl);
            asm_mdl = nullptr;
        }
        std::wstring disk_ex =
            DaemonSessionState::resolve_disk_file((out_dir / (mname + L".asm")).wstring());
        if (!disk_ex.empty() && !overwrite) {
            return ctx.err("VALIDATION_ERROR",
                           "Target assembly already exists on disk: " + utf8(disk_ex) +
                               " (create=true refuses overwrite).",
                           "asm_preflight");
        }
        std::wstring tmpl = asm_template_path(req);
        if (tmpl.empty())
            return ctx.err("VALIDATION_ERROR", "Creo mmns_asm_design_abs.asm template not found.");

        ProMdlName tmn = L"mmns_asm_design_abs";
        ProMdl tmpl_mdl = nullptr;
        bool tmpl_already =
            (ProMdlnameInit(tmn, PRO_MDLFILE_ASSEMBLY, &tmpl_mdl) == PRO_TK_NO_ERROR && tmpl_mdl);
        if (!tmpl_already) {
            ProPath tp = {};
            wcscpy_s(tp, PRO_PATH_SIZE, tmpl.c_str());
            ProError lerr = ProMdlFiletypeLoad(tp, PRO_MDLFILE_UNUSED, PRO_B_FALSE, &tmpl_mdl);
            if (lerr != PRO_TK_NO_ERROR || !tmpl_mdl)
                return ctx.err("REGEN_FAILED", "Failed to load assembly template", "asm_create",
                               static_cast<int>(lerr));
        }
        ProError cerr = ProMdlnameCopy(tmpl_mdl, mn, &asm_mdl);
        if (!tmpl_already && tmpl_mdl)
            ProMdlErase(tmpl_mdl);
        if (cerr != PRO_TK_NO_ERROR || !asm_mdl)
            return ctx.err("REGEN_FAILED", "ProMdlnameCopy from assembly template failed",
                           "asm_create", static_cast<int>(cerr));
        created_fresh = true;
        // Lock newly created assembly to unified 0.001mm absolute accuracy (template defaults to 0.01mm)
        const double init_acc = req.value("accuracy_mm", 0.001);
        if (std::isfinite(init_acc) && init_acc > 0.0)
            apply_absolute_accuracy_mm(ctx.session, asm_mdl, init_acc);
    } else if (!in_session) {
        ScopedWorkDir wd_load(out_dir.wstring());
        bool loaded_by_daemon = false;
        std::string lmsg;
        ProError lerr = ctx.session.resolve_or_load_model(utf8(target_p.wstring()), asm_mdl,
                                                          loaded_by_daemon, lmsg);
        if (lerr != PRO_TK_NO_ERROR || !asm_mdl)
            return ctx.err("VALIDATION_ERROR", lmsg, "asm_load", static_cast<int>(lerr));
    }
    if (!created_fresh && req.contains("accuracy_mm") && req["accuracy_mm"].is_number()) {
        const double want_acc = req["accuracy_mm"].get<double>();
        if (std::isfinite(want_acc) && want_acc > 0.0)
            apply_absolute_accuracy_mm(ctx.session, asm_mdl, want_acc);
    }

    auto abort_cleanup = [&]() {
        if (created_fresh && asm_mdl) {
            ctx.session.forget_loaded(asm_mdl);
            ProMdlErase(asm_mdl);
            asm_mdl = nullptr;
        }
    };

    const double mm_scale = get_asm_mm_scale(ctx.session, asm_mdl);
    const ProSolid asm_solid = static_cast<ProSolid>(asm_mdl);

    // Track alias -> comp_id_path for sibling & nested constraint resolution
    auto refresh_alias_map = [&]() -> std::map<std::string, std::vector<int>> {
        std::vector<LeafInstance> dummy_leaves;
        std::map<std::string, int> dummy_bom;
        std::map<std::string, std::string> dummy_types;
        std::map<std::string, std::vector<int>> alias_paths;
        WalkCtx w{asm_solid, mm_scale, {}, &dummy_leaves, &dummy_bom, &dummy_types, &alias_paths};
        walk_assembly_recursive(w, asm_mdl, "");
        return alias_paths;
    };

    std::vector<std::string> placed_names;
    std::vector<std::string> removed_names;
    J asm_warnings = J::array();
    J snapshots_json = J::array();
    bool has_snapshots = false;

    for (size_t ai = 0; ai < actions.size(); ++ai) {
        const J &act = actions[ai];
        const std::string kind = act.value("action", "place");
        ctx.set_stage("asm_" + kind, static_cast<int>(ai));

        if (kind == "snapshot") {
            auto alias_paths = refresh_alias_map();
            J snames = J::array();
            std::string serr;
            if (!execute_snapshot_action(asm_mdl, act, mm_scale, alias_paths, snames, serr)) {
                abort_cleanup();
                return ctx.err("REGEN_FAILED", serr, "asm_snapshot", nullptr, static_cast<int>(ai));
            }
            snapshots_json = std::move(snames);
            has_snapshots = true;
            continue;
        }

        if (kind == "remove") {
            std::string inst = act.value("instance_name", act.value("component", ""));
            int comp_id = act.value("comp_id", -1);
            if (comp_id < 0 && !inst.empty()) {
                auto amap = refresh_alias_map();
                auto it = amap.find(to_upper_ascii(inst));
                if (it != amap.end() && it->second.size() == 1)
                    comp_id = it->second[0];
            }
            if (comp_id < 0) {
                abort_cleanup();
                return ctx.err("VALIDATION_ERROR",
                               "Component to remove not found: " + inst, "asm_remove", nullptr,
                               static_cast<int>(ai));
            }
            int *ids = nullptr;
            ProArrayAlloc(1, sizeof(int), 1, reinterpret_cast<ProArray *>(&ids));
            ids[0] = comp_id;
            ProFeatureDeleteOptions *dopts = nullptr;
            ProArrayAlloc(1, sizeof(ProFeatureDeleteOptions), 1,
                          reinterpret_cast<ProArray *>(&dopts));
            dopts[0] = PRO_FEAT_DELETE_CLIP;
            ProError derr = ProFeatureWithoptionsDelete(asm_solid, ids, dopts, PRO_REGEN_NO_FLAGS);
            ProArrayFree(reinterpret_cast<ProArray *>(&dopts));
            ProArrayFree(reinterpret_cast<ProArray *>(&ids));
            if (derr != PRO_TK_NO_ERROR) {
                abort_cleanup();
                return ctx.err("REGEN_FAILED", "Failed to remove assembly component", "asm_remove",
                               static_cast<int>(derr), static_cast<int>(ai));
            }
            removed_names.push_back(inst.empty() ? std::to_string(comp_id) : inst);
            continue;
        }

        if (kind == "place") {
            std::string comp_spec = act.value("component", "");
            if (comp_spec.empty()) {
                abort_cleanup();
                return ctx.err("VALIDATION_ERROR", "component is required for action='place'",
                               "asm_place", nullptr, static_cast<int>(ai));
            }
            // True-name shared ProMdl resolution (ZERO renaming! Identical parts reuse 1 ProMdl!)
            // If `comp_spec` is a relative path and was evicted by LRU(8), fall back to out_dir / work_dir.
            ProMdl child_mdl = nullptr;
            bool child_loaded = false;
            std::string cerr_msg;
            fs::path comp_p(wide(comp_spec));
            ProError lerr = PRO_TK_E_NOT_FOUND;
            if (comp_p.is_absolute() && comp_p.has_parent_path()) {
                ScopedWorkDir wd_abs(comp_p.parent_path().wstring());
                lerr = ctx.session.resolve_or_load_model(comp_spec, child_mdl, child_loaded,
                                                         cerr_msg);
            } else {
                lerr = ctx.session.resolve_or_load_model(comp_spec, child_mdl, child_loaded,
                                                         cerr_msg);
            }
            if ((lerr != PRO_TK_NO_ERROR || !child_mdl) && !comp_p.is_absolute()) {
                std::wstring comp_w = wide(comp_spec);
                std::vector<fs::path> search_dirs;
                if (!out_dir.empty())
                    search_dirs.push_back(out_dir);
                if (!req_work_dir.empty() && req_work_dir != out_dir)
                    search_dirs.push_back(req_work_dir);

                std::wstring resolved_abs;
                fs::path matched_dir;
                for (const auto &sdir : search_dirs) {
                    std::wstring cand = DaemonSessionState::resolve_disk_file((sdir / comp_w).wstring());
                    if (cand.empty() && fs::path(comp_w).extension().empty()) {
                        cand = DaemonSessionState::resolve_disk_file((sdir / (comp_w + L".prt")).wstring());
                        if (cand.empty())
                            cand = DaemonSessionState::resolve_disk_file((sdir / (comp_w + L".asm")).wstring());
                    }
                    if (!cand.empty()) {
                        resolved_abs = cand;
                        matched_dir = fs::path(cand).parent_path();
                        break;
                    }
                }
                if (!resolved_abs.empty()) {
                    ScopedWorkDir wd_child(matched_dir.wstring());
                    lerr = ctx.session.resolve_or_load_model(utf8(resolved_abs), child_mdl,
                                                             child_loaded, cerr_msg);
                }
            }
            if (lerr != PRO_TK_NO_ERROR || !child_mdl) {
                abort_cleanup();
                return ctx.err("VALIDATION_ERROR", cerr_msg, "asm_place_load",
                               static_cast<int>(lerr), static_cast<int>(ai));
            }

            ProMatrix init_pos = {};
            set_identity_matrix(init_pos);
            bool has_transform = act.contains("transform") && act["transform"].is_object();
            if (has_transform)
                build_transform_matrix(act["transform"], mm_scale, init_pos);

            ProAsmcomp comp = {};
            ProError aerr = ProAsmcompAssemble(static_cast<ProAssembly>(asm_mdl),
                                               static_cast<ProSolid>(child_mdl), init_pos, &comp);
            if (aerr != PRO_TK_NO_ERROR) {
                abort_cleanup();
                return ctx.err("REGEN_FAILED",
                               "ProAsmcompAssemble failed (" +
                                   std::to_string(static_cast<int>(aerr)) + ")",
                               "asm_place", static_cast<int>(aerr), static_cast<int>(ai));
            }

            // Optional logical instance alias on the assembly feature (NEVER renames child ProMdl!)
            std::string inst_name = act.value("instance_name", "");
            if (!inst_name.empty()) {
                std::wstring wn = wide(inst_name);
                if (wn.size() >= PRO_NAME_SIZE)
                    wn = wn.substr(0, PRO_NAME_SIZE - 1);
                ProName pn = {};
                wcscpy_s(pn, PRO_NAME_SIZE, wn.c_str());
                ProModelitemNameSet(&comp, pn);
            } else {
                ProMdlName cmn = {};
                ProMdlMdlnameGet(child_mdl, cmn);
                inst_name = utf8(cmn) + "#" + std::to_string(comp.id);
            }

            // Apply placement constraints OR Phase 3 Kinematic Joint (Pin / Slider)
            J joint_spec;
            if (act.contains("joint") && act["joint"].is_object()) {
                joint_spec = act["joint"];
            } else if (act.contains("constraints") && act["constraints"].is_array() &&
                       !act["constraints"].empty() && act["constraints"][0].is_object()) {
                std::string t0 = to_upper_ascii(act["constraints"][0].value("type", ""));
                if (t0 == "PIN" || t0 == "SLIDER")
                    joint_spec = act["constraints"][0];
            }

            if (joint_spec.is_object() && !joint_spec.empty()) {
                auto alias_paths = refresh_alias_map();
                std::string j_err_msg;
                ProError jerr = apply_kinematic_joint(ctx.session, asm_solid, child_mdl, comp,
                                                      joint_spec, mm_scale, alias_paths, j_err_msg);
                if (jerr != PRO_TK_NO_ERROR) {
                    abort_cleanup();
                    return ctx.err("REGEN_FAILED", j_err_msg, "asm_joint_set",
                                   static_cast<int>(jerr), static_cast<int>(ai));
                }
                placed_names.push_back(inst_name);
                continue;
            }

            J c_arr = (act.contains("constraints") && act["constraints"].is_array())
                          ? act["constraints"]
                          : J::array();
            if (c_arr.empty()) {
                if (has_transform)
                    c_arr.push_back({{"type", "fix"}});
                else
                    c_arr.push_back({{"type", "default"}});
            }

            auto alias_paths = refresh_alias_map();
            ProAsmcompconstraint *clist = nullptr;
            ProArrayAlloc(0, sizeof(ProAsmcompconstraint), 1, reinterpret_cast<ProArray *>(&clist));
            std::string c_err_msg;
            ProError c_err = PRO_TK_NO_ERROR;

            for (const auto &cdef : c_arr) {
                std::string ctype_str = to_upper_ascii(cdef.value("type", "default"));
                ProAsmcompconstraint hc = nullptr;
                ProAsmcompconstraintAlloc(&hc);
                if (ctype_str == "DEFAULT") {
                    ProAsmcompconstraintTypeSet(hc, PRO_ASM_DEF_PLACEMENT);
                } else if (ctype_str == "FIX" || ctype_str == "FIXED") {
                    ProAsmcompconstraintTypeSet(hc, PRO_ASM_FIX);
                } else if (ctype_str == "CSYS") {
                    ProAsmcompconstraintTypeSet(hc, PRO_ASM_CSYS);
                    ProMdl asm_target_mdl = asm_mdl;
                    std::vector<int> asm_path;
                    if (!resolve_asm_component_target(asm_solid, cdef, alias_paths, asm_target_mdl,
                                                      asm_path, c_err_msg)) {
                        ProAsmcompconstraintFree(hc);
                        c_err = PRO_TK_E_NOT_FOUND;
                        break;
                    }
                    J aref = cdef.contains("asm_ref") ? cdef["asm_ref"] : J{{"kind", "csys"}};
                    J cref = cdef.contains("comp_ref") ? cdef["comp_ref"] : J{{"kind", "csys"}};
                    ProSelection asel = nullptr, csel = nullptr;
                    ProDatumside aside = PRO_DATUM_SIDE_NONE, cside = PRO_DATUM_SIDE_NONE;
                    c_err = resolve_constraint_selection(ctx.session, asm_solid, asm_target_mdl,
                                                         asm_path, aref, asel, aside, c_err_msg);
                    if (c_err == PRO_TK_NO_ERROR) {
                        std::vector<int> comp_path = {comp.id};
                        c_err = resolve_constraint_selection(ctx.session, asm_solid, child_mdl,
                                                             comp_path, cref, csel, cside,
                                                             c_err_msg);
                    }
                    if (c_err != PRO_TK_NO_ERROR) {
                        if (asel) ProSelectionFree(&asel);
                        if (csel) ProSelectionFree(&csel);
                        ProAsmcompconstraintFree(hc);
                        break;
                    }
                    ProAsmcompconstraintAsmreferenceSet(hc, asel, PRO_DATUM_SIDE_NONE);
                    ProAsmcompconstraintCompreferenceSet(hc, csel, PRO_DATUM_SIDE_NONE);
                    ProSelectionFree(&asel);
                    ProSelectionFree(&csel);
                } else if (ctype_str == "MATE" || ctype_str == "MATE_OFFSET" ||
                           ctype_str == "ALIGN" || ctype_str == "ALIGN_OFFSET" ||
                           ctype_str == "COAXIAL" || ctype_str == "INSERT") {
                    bool is_mate = (ctype_str == "MATE" || ctype_str == "MATE_OFFSET");
                    bool is_insert = (ctype_str == "INSERT" || ctype_str == "COAXIAL");
                    double off_mm = cdef.value("offset_mm", cdef.value("offset", 0.0));
                    bool has_off = (std::fabs(off_mm) > 1e-6) ||
                                   ctype_str == "MATE_OFFSET" || ctype_str == "ALIGN_OFFSET";

                    ProMdl asm_target_mdl = asm_mdl;
                    std::vector<int> asm_path;
                    if (!resolve_asm_component_target(asm_solid, cdef, alias_paths, asm_target_mdl,
                                                      asm_path, c_err_msg)) {
                        ProAsmcompconstraintFree(hc);
                        c_err = PRO_TK_E_NOT_FOUND;
                        break;
                    }
                    if (!cdef.contains("asm_ref") || !cdef.contains("comp_ref")) {
                        c_err_msg = "mate/align constraint requires both asm_ref and comp_ref.";
                        ProAsmcompconstraintFree(hc);
                        c_err = PRO_TK_BAD_INPUTS;
                        break;
                    }
                    ProSelection asel = nullptr, csel = nullptr;
                    ProDatumside aside = PRO_DATUM_SIDE_NONE, cside = PRO_DATUM_SIDE_NONE;
                    c_err = resolve_constraint_selection(ctx.session, asm_solid, asm_target_mdl,
                                                         asm_path, cdef["asm_ref"], asel, aside,
                                                         c_err_msg);
                    if (c_err == PRO_TK_NO_ERROR) {
                        std::vector<int> comp_path = {comp.id};
                        c_err = resolve_constraint_selection(ctx.session, asm_solid, child_mdl,
                                                             comp_path, cdef["comp_ref"], csel,
                                                             cside, c_err_msg);
                    }
                    if (c_err != PRO_TK_NO_ERROR) {
                        if (asel) ProSelectionFree(&asel);
                        if (csel) ProSelectionFree(&csel);
                        ProAsmcompconstraintFree(hc);
                        break;
                    }
                    // Allow explicit top-level asm_side / comp_side overrides ("yellow"|"red"|"none")
                    auto parse_side_override = [&](const char *k, ProDatumside &s) {
                        if (cdef.contains(k) && cdef[k].is_string()) {
                            std::string sv = to_upper_ascii(cdef[k].get<std::string>());
                            if (sv == "YELLOW")
                                s = PRO_DATUM_SIDE_YELLOW;
                            else if (sv == "RED")
                                s = PRO_DATUM_SIDE_RED;
                            else if (sv == "NONE")
                                s = PRO_DATUM_SIDE_NONE;
                        }
                    };
                    parse_side_override("asm_side", aside);
                    parse_side_override("comp_side", cside);

                    ProAsmcompConstrType pt =
                        is_mate ? (has_off ? PRO_ASM_MATE_OFF : PRO_ASM_MATE)
                                : (has_off ? PRO_ASM_ALIGN_OFF : PRO_ASM_ALIGN);
                    if (is_insert) {
                        ProModelitem ami = {}, cmi = {};
                        ProSelectionModelitemGet(asel, &ami);
                        ProSelectionModelitemGet(csel, &cmi);
                        if (ami.type == PRO_SURFACE && cmi.type == PRO_SURFACE)
                            pt = PRO_ASM_INSERT;
                        else
                            pt = PRO_ASM_ALIGN;
                    }
                    ProAsmcompconstraintTypeSet(hc, pt);
                    ProAsmcompconstraintAsmreferenceSet(hc, asel, aside);
                    ProAsmcompconstraintCompreferenceSet(hc, csel, cside);
                    if (has_off)
                        ProAsmcompconstraintOffsetSet(hc, off_mm / mm_scale);
                    ProSelectionFree(&asel);
                    ProSelectionFree(&csel);
                } else {
                    c_err_msg = "Unsupported assembly constraint type: " + ctype_str;
                    ProAsmcompconstraintFree(hc);
                    c_err = PRO_TK_BAD_INPUTS;
                    break;
                }
                ProArrayObjectAdd(reinterpret_cast<ProArray *>(&clist), PRO_VALUE_UNUSED, 1, &hc);
            }

            if (c_err != PRO_TK_NO_ERROR) {
                ProAsmcompconstraintArrayFree(clist);
                abort_cleanup();
                return ctx.err("VALIDATION_ERROR", c_err_msg, "asm_constraint_resolve",
                               static_cast<int>(c_err), static_cast<int>(ai));
            }
            ProError serr = ProAsmcompConstraintsSet(nullptr, &comp, clist);
            ProAsmcompconstraintArrayFree(clist);
            if (serr != PRO_TK_NO_ERROR) {
                abort_cleanup();
                return ctx.err("REGEN_FAILED",
                               "ProAsmcompConstraintsSet failed (" +
                                   std::to_string(static_cast<int>(serr)) + ")",
                               "asm_constraint_set", static_cast<int>(serr), static_cast<int>(ai));
            }
            ProAsmcompRegenerate(&comp, PRO_B_FALSE);
            ProBoolean is_placed = PRO_B_TRUE;
            ProBoolean is_under = PRO_B_FALSE;
            ProAsmcompIsPlaced(&comp, &is_placed);
            ProAsmcompIsUnderconstrained(&comp, &is_under);
            if (is_placed != PRO_B_TRUE) {
                asm_warnings.push_back(
                    "Component '" + inst_name +
                    "' constraints did not achieve placed state (check mate/align orientation parity).");
            } else if (is_under == PRO_B_TRUE) {
                asm_warnings.push_back("Component '" + inst_name + "' is underconstrained.");
            }
            placed_names.push_back(inst_name);
            continue;
        }

        abort_cleanup();
        return ctx.err("VALIDATION_ERROR", "Unsupported v2_assemble action: " + kind, "asm_action",
                       nullptr, static_cast<int>(ai));
    }

    // Regenerate assembly after all placements
    ctx.set_stage("asm_regenerate");
    ProError rerr = ProSolidRegenerate(asm_solid, PRO_REGEN_NO_FLAGS);
    if (rerr != PRO_TK_NO_ERROR) {
        abort_cleanup();
        return ctx.err("REGEN_FAILED",
                       "Assembly regeneration failed (" + std::to_string(static_cast<int>(rerr)) +
                           ")",
                       "asm_regenerate", static_cast<int>(rerr));
    }

    // Optional top-level apply_snapshot / save_snapshot shortcuts
    if (req.contains("apply_snapshot") && req["apply_snapshot"].is_string() &&
        !req["apply_snapshot"].get<std::string>().empty()) {
        auto alias_paths = refresh_alias_map();
        J snames;
        std::string serr;
        if (!execute_snapshot_action(asm_mdl,
                                     {{"op", "apply"}, {"name", req["apply_snapshot"]}},
                                     mm_scale, alias_paths, snames, serr)) {
            abort_cleanup();
            return ctx.err("REGEN_FAILED", serr, "asm_apply_snapshot");
        }
        ProSolidRegenerate(asm_solid, PRO_REGEN_NO_FLAGS);
        snapshots_json = std::move(snames);
        has_snapshots = true;
    }
    if (req.contains("save_snapshot") && req["save_snapshot"].is_string() &&
        !req["save_snapshot"].get<std::string>().empty()) {
        auto alias_paths = refresh_alias_map();
        J snames;
        std::string serr;
        if (!execute_snapshot_action(asm_mdl,
                                     {{"op", "create"}, {"name", req["save_snapshot"]}},
                                     mm_scale, alias_paths, snames, serr)) {
            abort_cleanup();
            return ctx.err("REGEN_FAILED", serr, "asm_save_snapshot");
        }
        snapshots_json = std::move(snames);
        has_snapshots = true;
    }

    // Optional Phase 3 Discrete Kinematic Envelope Sweep
    J sweep_report = nullptr;
    bool has_sweep = false;
    const std::vector<AllowlistRule> allow_rules = parse_allowlist(req);
    if (req.contains("kinematic_sweep") && req["kinematic_sweep"].is_object()) {
        ctx.set_stage("asm_kinematic_sweep");
        auto alias_paths = refresh_alias_map();
        J snap_created = J::array();
        std::string serr;
        if (!execute_kinematic_sweep(ctx.session, asm_mdl, mm_scale, req["kinematic_sweep"],
                                     allow_rules, alias_paths, sweep_report, snap_created, serr)) {
            abort_cleanup();
            return ctx.err("REGEN_FAILED", serr, "asm_kinematic_sweep");
        }
        has_sweep = true;
        if (!snap_created.empty()) {
            for (const auto &sn : snap_created)
                snapshots_json.push_back(sn);
            has_snapshots = true;
        }
    }

    // Save + Reload verification (uses ScopedWorkDir for assembly sub-component resolution)
    FastSummaryResult pre_s = compute_fast_summary(asm_mdl, &ctx.session, false, false);
    FastSummaryResult final_s = pre_s;
    bool saved_reloaded = false;
    bool fp_matched = true;
    std::wstring saved_disk;

    if (do_save) {
        ctx.set_stage("asm_save");
        ScopedWorkDir wd_save(out_dir.wstring());
        ProPath dest = {};
        wcscpy_s(dest, PRO_PATH_SIZE, out_dir.wstring().c_str());
        ProError serr = ProMdlnameBackup(asm_mdl, dest);
        if (serr != PRO_TK_NO_ERROR) {
            abort_cleanup();
            return ctx.err("REGEN_FAILED",
                           "Assembly ProMdlnameBackup failed (" +
                               std::to_string(static_cast<int>(serr)) + ")",
                           "asm_save", static_cast<int>(serr));
        }
        saved_disk = DaemonSessionState::resolve_disk_file((out_dir / (mname + L".asm")).wstring());
        if (do_verify_reload && !saved_disk.empty()) {
            ctx.set_stage("asm_reload_verify");
            ctx.session.forget_loaded(asm_mdl);
            int wid = -1;
            if (ProMdlWindowGet(asm_mdl, &wid) == PRO_TK_NO_ERROR && wid >= 0)
                ProWindowDelete(wid);
            ProMdlErase(asm_mdl);
            asm_mdl = nullptr;

            ProPath rp = {};
            wcscpy_s(rp, PRO_PATH_SIZE, saved_disk.c_str());
            ProError lerr = ProMdlFiletypeLoad(rp, PRO_MDLFILE_UNUSED, PRO_B_FALSE, &asm_mdl);
            if (lerr != PRO_TK_NO_ERROR || !asm_mdl) {
                return ctx.err("REGEN_FAILED", "Assembly reload verification failed",
                               "asm_reload_load", static_cast<int>(lerr));
            }
            ProError rr = ProSolidRegenerate(static_cast<ProSolid>(asm_mdl), PRO_REGEN_NO_FLAGS);
            if (rr != PRO_TK_NO_ERROR) {
                return ctx.err("REGEN_FAILED", "Assembly regenerate after reload failed",
                               "asm_reload_regen", static_cast<int>(rr));
            }
            final_s = compute_fast_summary(asm_mdl, &ctx.session);
            fp_matched = pre_s.fingerprint_matches(final_s);
            if (!fp_matched) {
                return ctx.err("ASSERTION_FAILED",
                               "Assembly geometry fingerprint drifted after save/reload.",
                               "asm_reload_compare");
            }
            saved_reloaded = true;
        }
    } else {
        final_s = compute_fast_summary(asm_mdl, &ctx.session);
    }

    if (asm_mdl && !ctx.session.is_daemon_loaded(asm_mdl)) {
        ctx.session.loaded_lru.push_back(DaemonLoadedEntry{
            asm_mdl, DaemonSessionState::to_upper(mname), PRO_MDL_ASSEMBLY,
            saved_disk.empty() ? raw_path : saved_disk, ++ctx.session.access_seq});
        ctx.session.enforce_lru_cap(asm_mdl);
    }

    // Recursive multi-level walk for BOM, shared counts, and world transforms
    ctx.set_stage("asm_walk_bom");
    std::vector<LeafInstance> leaves;
    std::map<std::string, int> bom_counts;
    std::map<std::string, std::string> bom_types;
    std::map<std::string, std::vector<int>> alias_paths;
    WalkCtx wctx{static_cast<ProSolid>(asm_mdl), mm_scale, {}, &leaves, &bom_counts, &bom_types,
                 &alias_paths};
    walk_assembly_recursive(wctx, asm_mdl, "");

    // Map comp_id_path -> leaf index for quick interference attribution
    std::map<std::vector<int>, size_t> path_to_leaf;
    J components_json = J::array();
    for (size_t i = 0; i < leaves.size(); ++i) {
        const auto &lf = leaves[i];
        path_to_leaf[lf.comp_id_path] = i;
        J trf_arr = J::array();
        for (int r = 0; r < 4; ++r) {
            double c0 = lf.world_trf[r][0], c1 = lf.world_trf[r][1], c2 = lf.world_trf[r][2],
                   c3 = lf.world_trf[r][3];
            if (r == 3) {
                c0 *= mm_scale;
                c1 *= mm_scale;
                c2 *= mm_scale;
            }
            trf_arr.push_back({std::round(c0 * 1e6) / 1e6, std::round(c1 * 1e6) / 1e6,
                               std::round(c2 * 1e6) / 1e6, std::round(c3 * 1e6) / 1e6});
        }
        J cj = {
            {"instance_name", lf.instance_name},
            {"model_name", lf.model_name},
            {"model_type", lf.model_type},
            {"comp_id_path", lf.comp_id_path},
            {"depth", lf.comp_id_path.size()},
            {"shared_instance_count", bom_counts[lf.model_name]},
            {"transform_4x4", std::move(trf_arr)},
        };
        if (lf.bbox_valid) {
            cj["world_bbox_mm"] = {
                {"min",
                 {std::round(lf.world_bbox_min[0] * 1e4) / 1e4,
                  std::round(lf.world_bbox_min[1] * 1e4) / 1e4,
                  std::round(lf.world_bbox_min[2] * 1e4) / 1e4}},
                {"max",
                 {std::round(lf.world_bbox_max[0] * 1e4) / 1e4,
                  std::round(lf.world_bbox_max[1] * 1e4) / 1e4,
                  std::round(lf.world_bbox_max[2] * 1e4) / 1e4}},
            };
        }
        components_json.push_back(std::move(cj));
    }

    J bom_json = J::array();
    for (const auto &[m_nm, qty] : bom_counts) {
        bom_json.push_back({{"model_name", m_nm}, {"type", bom_types[m_nm]}, {"qty", qty}});
    }

    // Three-tier interference engine (FAIL / PASS_WITH_INTENT / PASS) + minimum clearance matrix
    J interference_json;
    J clearances_json;
    double min_clr_unused = -1.0;
    if (check_interf || compute_clr)
        ctx.set_stage("asm_interference_clearance");
    evaluate_interference_and_clearance(asm_mdl, mm_scale, leaves, allow_rules, check_interf,
                                        compute_clr, interference_json, clearances_json,
                                        min_clr_unused);

    std::string asm_ref = saved_disk.empty() ? final_s.origin_path : utf8(saved_disk);
    J resp = {
        {"model",
         {{"name", final_s.model_name},
          {"type", "assembly"},
          {"path", asm_ref},
          {"state_hash", final_s.state_hash}}},
        {"state_hash", final_s.state_hash},
        {"summary", final_s.to_summary_json()},
        {"fingerprint", final_s.to_fingerprint_json()},
        {"changes", {{"placed", placed_names}, {"removed", removed_names}}},
        {"components", std::move(components_json)},
        {"bom_summary", std::move(bom_json)},
        {"interference", std::move(interference_json)},
        {"clearances", std::move(clearances_json)},
        {"warnings", std::move(asm_warnings)},
        {"verified", {{"saved_reloaded", saved_reloaded}, {"fingerprint_matched", fp_matched}}},
    };
    if (has_sweep)
        resp["kinematic_sweep"] = std::move(sweep_report);
    if (has_snapshots)
        resp["snapshots"] = std::move(snapshots_json);
    return ctx.ok(std::move(resp));
}

} // namespace creov2
