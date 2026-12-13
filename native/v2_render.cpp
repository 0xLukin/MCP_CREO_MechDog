// v2_render.cpp - GUI capability check, 6-view orthogonal rendering, and zero-pollution
// true 3D planar cross-section rendering via ProXSectionPlanarCreate + ProMdlCombStateCreate/Activate.
#include "pch.h"
#include "v2_context.h"
#include "preview.h"
#include <ProAsmcomp.h>
#include <ProAsmcomppath.h>
#include <ProXsec.h>
#include <ProCombstate.h>
#include <ProDtmPln.h>
#include <ProWindows.h>
#include <ProView.h>

#include <cmath>
#include <filesystem>
#include <set>

namespace creov2 {

namespace {

std::wstring strip_name_ext_upper(std::wstring s) {
    s = DaemonSessionState::to_upper(DaemonSessionState::strip_creo_version(s));
    size_t slash = s.find_last_of(L"\\/");
    if (slash != std::wstring::npos)
        s = s.substr(slash + 1);
    if (s.size() >= 4 && (s.substr(s.size() - 4) == L".PRT" || s.substr(s.size() - 4) == L".ASM"))
        s = s.substr(0, s.size() - 4);
    return s;
}

struct XsecExcludeCollector {
    ProSolid root_asm = nullptr;
    const std::set<std::wstring> *exclude_upper = nullptr;
    std::vector<int> cur_path;
    std::vector<ProSelection> selections;
};

ProError collect_xsec_exclude_cb(ProFeature *f, ProError st, ProAppData data) {
    if (st != PRO_TK_NO_ERROR)
        return PRO_TK_NO_ERROR;
    auto *ctx = static_cast<XsecExcludeCollector *>(data);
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
    if (ctx->cur_path.size() >= PRO_MAX_ASSEM_LEVEL)
        return PRO_TK_NO_ERROR;
    ctx->cur_path.push_back(f->id);

    ProMdlName cmn = {};
    std::wstring mname_up;
    if (ProMdlMdlnameGet(child, cmn) == PRO_TK_NO_ERROR)
        mname_up = strip_name_ext_upper(cmn);

    ProName fname = {};
    std::wstring iname_up;
    if (ProModelitemNameGet(f, fname) == PRO_TK_NO_ERROR && fname[0])
        iname_up = strip_name_ext_upper(fname);

    bool matched = (!mname_up.empty() && ctx->exclude_upper->count(mname_up) > 0) ||
                   (!iname_up.empty() && ctx->exclude_upper->count(iname_up) > 0);

    ProMdlType ctype = PRO_MDL_PART;
    ProMdlTypeGet(child, &ctype);
    if (matched) {
        ProIdTable id_tab = {};
        int depth = static_cast<int>(ctx->cur_path.size());
        for (int i = 0; i < depth; ++i)
            id_tab[i] = ctx->cur_path[static_cast<size_t>(i)];
        ProAsmcomppath cpath = {};
        ProModelitem mi = {};
        ProSelection sel = nullptr;
        if (ProAsmcomppathInit(ctx->root_asm, id_tab, depth, &cpath) == PRO_TK_NO_ERROR &&
            ProMdlToModelitem(child, &mi) == PRO_TK_NO_ERROR &&
            ProSelectionAlloc(&cpath, &mi, &sel) == PRO_TK_NO_ERROR && sel) {
            ctx->selections.push_back(sel);
        }
    } else if (ctype == PRO_MDL_ASSEMBLY) {
        ProSolidFeatVisit(static_cast<ProSolid>(child), collect_xsec_exclude_cb, nullptr, ctx);
    }

    ctx->cur_path.pop_back();
    return PRO_TK_NO_ERROR;
}

void build_view_matrix(const double eye_in[3], const double up_in[3], ProMatrix out) {
    auto norm3 = [](double v[3]) {
        double l = std::sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2]);
        if (l > 1e-12) {
            v[0] /= l;
            v[1] /= l;
            v[2] /= l;
        }
    };
    double eye[3] = {eye_in[0], eye_in[1], eye_in[2]};
    double up[3] = {up_in[0], up_in[1], up_in[2]};
    norm3(eye);
    // right = up x eye
    double right[3] = {up[1] * eye[2] - up[2] * eye[1], up[2] * eye[0] - up[0] * eye[2],
                       up[0] * eye[1] - up[1] * eye[0]};
    double rl = std::sqrt(right[0] * right[0] + right[1] * right[1] + right[2] * right[2]);
    if (rl < 1e-6) {
        // Fallback up vector if parallel to eye
        double alt_up[3] = {0, 0, 1};
        right[0] = alt_up[1] * eye[2] - alt_up[2] * eye[1];
        right[1] = alt_up[2] * eye[0] - alt_up[0] * eye[2];
        right[2] = alt_up[0] * eye[1] - alt_up[1] * eye[0];
    }
    norm3(right);
    // Re-orthogonalize up = eye x right
    double true_up[3] = {eye[1] * right[2] - eye[2] * right[1],
                         eye[2] * right[0] - eye[0] * right[2],
                         eye[0] * right[1] - eye[1] * right[0]};
    norm3(true_up);

    // Creo ProViewMatrixSet uses column vectors: col0=+ScreenX, col1=+ScreenY, col2=+ScreenZ(eye)
    memset(out, 0, sizeof(ProMatrix));
    for (int r = 0; r < 3; ++r) {
        out[r][0] = right[r];
        out[r][1] = true_up[r];
        out[r][2] = eye[r];
    }
    out[3][3] = 1.0;
}

bool named_view_matrix(const std::string &name, ProMatrix out) {
    if (name == "iso" || name == "isometric") {
        memcpy(out, preview_isometric_view, sizeof(ProMatrix));
        return true;
    }
    if (name == "front") {
        const double eye[3] = {0, 0, 1}, up[3] = {0, 1, 0};
        build_view_matrix(eye, up, out);
        return true;
    }
    if (name == "back") {
        const double eye[3] = {0, 0, -1}, up[3] = {0, 1, 0};
        build_view_matrix(eye, up, out);
        return true;
    }
    if (name == "right") {
        const double eye[3] = {1, 0, 0}, up[3] = {0, 1, 0};
        build_view_matrix(eye, up, out);
        return true;
    }
    if (name == "left") {
        const double eye[3] = {-1, 0, 0}, up[3] = {0, 1, 0};
        build_view_matrix(eye, up, out);
        return true;
    }
    if (name == "top") {
        const double eye[3] = {0, 1, 0}, up[3] = {0, 0, -1};
        build_view_matrix(eye, up, out);
        return true;
    }
    if (name == "bottom") {
        const double eye[3] = {0, -1, 0}, up[3] = {0, 0, 1};
        build_view_matrix(eye, up, out);
        return true;
    }
    return false;
}

struct ScopedInstantViewGuard {
    std::wstring prev_max_time;
    std::wstring prev_min_steps;
    bool has_max_time = false;
    bool has_min_steps = false;

    ScopedInstantViewGuard() {
        ProName k1 = L"MAX_ANIMATION_TIME";
        ProPath v1 = {};
        if (ProConfigoptionGet(k1, v1) == PRO_TK_NO_ERROR) {
            prev_max_time = v1;
            has_max_time = true;
            ProPath z = L"0.0";
            ProConfigoptSet(k1, z);
        }
        ProName k2 = L"MIN_ANIMATION_STEPS";
        ProPath v2 = {};
        if (ProConfigoptionGet(k2, v2) == PRO_TK_NO_ERROR) {
            prev_min_steps = v2;
            has_min_steps = true;
            ProPath one = L"1";
            ProConfigoptSet(k2, one);
        }
    }

    ~ScopedInstantViewGuard() {
        if (has_max_time) {
            ProName k1 = L"MAX_ANIMATION_TIME";
            ProPath v1 = {};
            wcscpy_s(v1, PRO_PATH_SIZE, prev_max_time.c_str());
            ProConfigoptSet(k1, v1);
        }
        if (has_min_steps) {
            ProName k2 = L"MIN_ANIMATION_STEPS";
            ProPath v2 = {};
            wcscpy_s(v2, PRO_PATH_SIZE, prev_min_steps.c_str());
            ProConfigoptSet(k2, v2);
        }
    }
};

struct ScopedRenderWindow {
    int win_id = -1;
    int prev_win = -1;
    bool created_new = false;

    bool bind(ProMdl mdl, std::string &err_out, ProError &code_out) {
        ProWindowCurrentGet(&prev_win);
        int existing = -1;
        if (ProMdlWindowGet(mdl, &existing) == PRO_TK_NO_ERROR && existing >= 0) {
            win_id = existing;
            created_new = false;
        } else {
            ProMdlName mn = {};
            ProMdlMdlnameGet(mdl, mn);
            ProMdlType mt = PRO_MDL_PART;
            ProMdlTypeGet(mdl, &mt);
            ProType ptype = (mt == PRO_MDL_ASSEMBLY)  ? PRO_ASSEMBLY
                            : (mt == PRO_MDL_DRAWING) ? PRO_DRAWING
                                                      : PRO_PART;
            code_out = ProObjectwindowMdlnameCreate(mn, ptype, &win_id);
            if (code_out != PRO_TK_NO_ERROR || win_id < 0) {
                err_out = "ProObjectwindowMdlnameCreate failed (no GUI session? code=" +
                          std::to_string(static_cast<int>(code_out)) + ")";
                return false;
            }
            // Never mark as newly deletable if Creo reused the existing base window (win_id == prev_win)
            created_new = (win_id != prev_win);
        }
        code_out = ProWindowCurrentSet(win_id);
        if (code_out != PRO_TK_NO_ERROR) {
            err_out = "ProWindowCurrentSet failed";
            return false;
        }
        code_out = ProMdlDisplay(mdl);
        if (code_out != PRO_TK_NO_ERROR) {
            err_out = "ProMdlDisplay failed (no GUI session? code=" +
                      std::to_string(static_cast<int>(code_out)) + ")";
            return false;
        }
        ProWindowActivate(win_id);
        return true;
    }

    void close() {
        const int closed_id = win_id;
        if (created_new && win_id >= 0 && win_id != prev_win) {
            ProWindowDelete(win_id);
            win_id = -1;
            created_new = false;
        }
        if (prev_win >= 0 && prev_win != closed_id) {
            ProWindowCurrentSet(prev_win);
            ProWindowActivate(prev_win);
            prev_win = -1;
        }
    }

    ~ScopedRenderWindow() {
        close();
    }
};

struct DatumPlaneInfo {
    int feat_id = -1;
    int surf_id = -1;
    std::string name;
    double normal[3] = {0, 0, 0};
    double origin[3] = {0, 0, 0};
};

ProError collect_datum_surf_cb(ProGeomitem *gi, ProError status, ProAppData data) {
    if (status != PRO_TK_NO_ERROR)
        return PRO_TK_NO_ERROR;
    if (gi->type == PRO_SURFACE) {
        *static_cast<int *>(data) = gi->id;
        return PRO_TK_USER_ABORT;
    }
    return PRO_TK_NO_ERROR;
}

struct DatumCollectCtx {
    ProMdl mdl = nullptr;
    std::vector<DatumPlaneInfo> planes;
};

ProError collect_datum_feat_cb(ProFeature *f, ProError status, ProAppData data) {
    if (status != PRO_TK_NO_ERROR)
        return PRO_TK_NO_ERROR;
    auto *ctx = static_cast<DatumCollectCtx *>(data);
    ProFeattype ft = PRO_FEAT_FIRST_FEAT;
    ProFeatStatus fs = PRO_FEAT_INVALID;
    if (ProFeatureTypeGet(f, &ft) != PRO_TK_NO_ERROR ||
        ProFeatureStatusGet(f, &fs) != PRO_TK_NO_ERROR)
        return PRO_TK_NO_ERROR;
    if (ft != PRO_FEAT_DATUM || fs != PRO_FEAT_ACTIVE)
        return PRO_TK_NO_ERROR;
    int sid = -1;
    ProFeatureGeomitemVisit(f, PRO_SURFACE, collect_datum_surf_cb, nullptr, &sid);
    if (sid < 0)
        return PRO_TK_NO_ERROR;
    ProSurface surf = nullptr;
    if (ProSurfaceInit(static_cast<ProSolid>(ctx->mdl), sid, &surf) != PRO_TK_NO_ERROR || !surf)
        return PRO_TK_NO_ERROR;
    ProGeomitemdata *gd = nullptr;
    if (ProSurfaceDataGet(surf, &gd) == PRO_TK_NO_ERROR && gd && gd->data.p_surface_data &&
        gd->data.p_surface_data->type == PRO_SRF_PLANE) {
        DatumPlaneInfo info;
        info.feat_id = f->id;
        info.surf_id = sid;
        ProName fn = {};
        if (ProModelitemNameGet(f, fn) == PRO_TK_NO_ERROR)
            info.name = utf8(fn);
        const auto &pl = gd->data.p_surface_data->srf_shape.plane;
        const double orient_sign =
            (gd->data.p_surface_data->orient == PRO_SURF_ORIENT_IN) ? -1.0 : 1.0;
        double nlen = std::sqrt(pl.e3[0] * pl.e3[0] + pl.e3[1] * pl.e3[1] + pl.e3[2] * pl.e3[2]);
        if (nlen > 1e-9) {
            for (int k = 0; k < 3; ++k) {
                info.normal[k] = (pl.e3[k] / nlen) * orient_sign;
                info.origin[k] = pl.origin[k];
            }
            ctx->planes.push_back(std::move(info));
        }
    }
    if (gd)
        ProGeomitemdataFree(&gd);
    return PRO_TK_NO_ERROR;
}

// Create an offset datum plane from an existing parallel datum plane in `mdl`.
// Returns surface_id >= 0 on success and populates out_created_feat_id.
int create_temp_offset_plane(ProMdl mdl, int base_surf_id, double offset_native,
                             const wchar_t *feat_name, int &out_created_feat_id) {
    out_created_feat_id = -1;
    ProElement root = nullptr;
    ProElementAlloc(PRO_E_FEATURE_TREE, &root);

    auto add = [](ProElement parent, ProElemId id) -> ProElement {
        ProElement e = nullptr;
        ProElementAlloc(id, &e);
        if (parent && e) ProElemtreeElementAdd(parent, nullptr, e);
        return e;
    };
    ProElement ft = add(root, PRO_E_FEATURE_TYPE);
    ProElementIntegerSet(ft, PRO_FEAT_DATUM);
    ProElement nm = add(root, PRO_E_STD_FEATURE_NAME);
    ProElementWstringSet(nm, const_cast<wchar_t *>(feat_name));

    ProElement constrs = add(root, PRO_E_DTMPLN_CONSTRAINTS);
    ProElement c = add(constrs, PRO_E_DTMPLN_CONSTRAINT);
    ProElement ct = add(c, PRO_E_DTMPLN_CONSTR_TYPE);
    ProElementIntegerSet(ct, PRO_DTMPLN_OFFS);

    ProModelitem ref_mi = {};
    ProModelitemInit(mdl, base_surf_id, PRO_SURFACE, &ref_mi);
    ProSelection ref_sel = nullptr;
    ProSelectionAlloc(nullptr, &ref_mi, &ref_sel);
    ProReference ref = nullptr;
    ProSelectionToReference(ref_sel, &ref);
    ProElement cr = add(c, PRO_E_DTMPLN_CONSTR_REF);
    ProElementReferenceSet(cr, ref);
    if (ref) ProReferenceFree(ref);
    if (ref_sel) ProSelectionFree(&ref_sel);

    ProElement co = add(c, PRO_E_DTMPLN_CONSTR_REF_OFFSET);
    ProElementDoubleSet(co, offset_native);

    ProModelitem mdl_mi = {};
    ProMdlToModelitem(mdl, &mdl_mi);
    ProSelection mdl_sel = nullptr;
    ProSelectionAlloc(nullptr, &mdl_mi, &mdl_sel);

    ProFeatureCreateOptions *opts = nullptr;
    ProArrayAlloc(1, sizeof(ProFeatureCreateOptions), 1, reinterpret_cast<ProArray *>(&opts));
    opts[0] = PRO_FEAT_CR_NO_OPTS;
    ProFeature feat = {};
    ProErrorlist errs = {};
    ProError err =
        ProFeatureWithoptionsCreate(mdl_sel, root, opts, PRO_REGEN_NO_FLAGS, &feat, &errs);
    ProArrayFree(reinterpret_cast<ProArray *>(&opts));
    ProSelectionFree(&mdl_sel);
    ProElementFree(&root);

    if (err != PRO_TK_NO_ERROR)
        return -1;
    out_created_feat_id = feat.id;
    int sid = -1;
    ProFeatureGeomitemVisit(&feat, PRO_SURFACE, collect_datum_surf_cb, nullptr, &sid);
    return sid;
}

bool capture_raster_view(ProMdl mdl, int win_id, ProMatrix view_mat, const std::wstring &out_file,
                         double w_in, double h_in, long long &out_bytes, std::string &err_msg,
                         bool needs_repaint = false, J *step_ms = nullptr) {
    const auto t0 = std::chrono::steady_clock::now();
    ProError err = ProViewMatrixSet(mdl, nullptr, view_mat);
    const auto t1 = std::chrono::steady_clock::now();
    if (err != PRO_TK_NO_ERROR) {
        err_msg = "ProViewMatrixSet failed (" + std::to_string(static_cast<int>(err)) + ")";
        return false;
    }
    ProWindowRefit(win_id);
    const auto t2 = std::chrono::steady_clock::now();
    if (needs_repaint) {
        err = ProWindowRepaint(win_id);
        if (err != PRO_TK_NO_ERROR) {
            err_msg = "ProWindowRepaint failed (" + std::to_string(static_cast<int>(err)) + ")";
            return false;
        }
    }
    const auto t3 = std::chrono::steady_clock::now();
    ProPath p = {};
    if (out_file.size() >= PRO_PATH_SIZE) {
        err_msg = "Output raster path exceeds PRO_PATH_SIZE";
        return false;
    }
    wcscpy_s(p, PRO_PATH_SIZE, out_file.c_str());
    err = ProRasterFileWrite(win_id, PRORASTERDEPTH_24, w_in, h_in, PRORASTERDPI_100,
                             PRORASTERTYPE_JPEG, p);
    const auto t4 = std::chrono::steady_clock::now();
    if (step_ms) {
        *step_ms = {
            {"mat", std::chrono::duration_cast<std::chrono::milliseconds>(t1 - t0).count()},
            {"refit", std::chrono::duration_cast<std::chrono::milliseconds>(t2 - t1).count()},
            {"repaint", std::chrono::duration_cast<std::chrono::milliseconds>(t3 - t2).count()},
            {"raster", std::chrono::duration_cast<std::chrono::milliseconds>(t4 - t3).count()},
        };
    }
    if (err != PRO_TK_NO_ERROR) {
        err_msg = "ProRasterFileWrite failed (" + std::to_string(static_cast<int>(err)) + ")";
        return false;
    }
    std::error_code ec;
    if (!std::filesystem::is_regular_file(out_file, ec)) {
        err_msg = "Raster output file was not created";
        return false;
    }
    out_bytes = static_cast<long long>(std::filesystem::file_size(out_file, ec));
    return out_bytes > 0;
}

void delete_temp_feature(ProSolid solid, int feat_id) {
    if (feat_id < 0)
        return;
    int *ids = nullptr;
    ProArrayAlloc(1, sizeof(int), 1, reinterpret_cast<ProArray *>(&ids));
    ids[0] = feat_id;
    ProFeatureDeleteOptions *opts = nullptr;
    ProArrayAlloc(1, sizeof(ProFeatureDeleteOptions), 1, reinterpret_cast<ProArray *>(&opts));
    opts[0] = PRO_FEAT_DELETE_CLIP;
    ProFeatureWithoptionsDelete(solid, ids, opts, PRO_REGEN_NO_FLAGS);
    ProArrayFree(reinterpret_cast<ProArray *>(&opts));
    ProArrayFree(reinterpret_cast<ProArray *>(&ids));
}

} // namespace

J handle_v2_render(JobContext &ctx, const J &req) {
    namespace fs = std::filesystem;
    const std::string target = req.value("target", "");
    const std::string mode = req.value("mode", "single");
    const std::string out_dir_utf8 = req.value("output_dir", "");
    const int width_px = std::clamp(req.value("width", mode == "six_views" ? 480 : 800), 256, 2048);
    const int height_px = std::clamp(req.value("height", mode == "six_views" ? 360 : 600), 256, 2048);
    const bool hide_datums = req.value("hide_datums", true);

    if (target.empty() || out_dir_utf8.empty())
        return ctx.err("VALIDATION_ERROR", "target and output_dir are required for v2_render");

    // Check GUI capability before touching models
    int probe_win = -1;
    if (ProWindowCurrentGet(&probe_win) != PRO_TK_NO_ERROR && !ctx.session.watchdog.gui_available) {
        return ctx.err("CAPABILITY_UNAVAILABLE",
                       "Creo session has no active GUI graphics window (-g:no_graphics?).",
                       "render_gui_check", nullptr, -1, "", nullptr,
                       "Start Creo Parametric with GUI graphics enabled before calling creo_render.");
    }

    ctx.set_stage("render_load");
    ProMdl src_mdl = nullptr;
    bool loaded_by_daemon = false;
    std::string errmsg;
    ProError lerr = ctx.session.resolve_or_load_model(target, src_mdl, loaded_by_daemon, errmsg);
    if (lerr != PRO_TK_NO_ERROR || !src_mdl)
        return ctx.err("VALIDATION_ERROR", errmsg, "render_load", static_cast<int>(lerr));

    fs::path out_dir(wide(out_dir_utf8));
    std::error_code ec;
    fs::create_directories(out_dir, ec);

    const double w_in = static_cast<double>(width_px) / 100.0;
    const double h_in = static_cast<double>(height_px) / 100.0;

    FastSummaryResult before_s = compute_fast_summary(src_mdl, &ctx.session);
    J images = J::array();

    // =========================================================================
    // Mode 1 & 2: single | six_views (zero model mutation)
    // =========================================================================
    if (mode == "single" || mode == "six_views") {
        ctx.set_stage("render_" + mode);
        const auto tr0 = std::chrono::steady_clock::now();
        ScopedInstantViewGuard instant_view_guard;
        ScopedRenderWindow rwin;
        std::string werr;
        ProError wcode = PRO_TK_NO_ERROR;
        if (!rwin.bind(src_mdl, werr, wcode)) {
            return ctx.err("CAPABILITY_UNAVAILABLE", werr, "render_bind_window",
                           static_cast<int>(wcode), -1, "", nullptr,
                           "Ensure Creo Parametric is running with an interactive GUI session.");
        }
        const auto tr_bind = std::chrono::duration_cast<std::chrono::milliseconds>(
                                 std::chrono::steady_clock::now() - tr0)
                                 .count();

        PreviewStepOutcome dummy_outcome;
        PreviewDatumDisplayGuard datum_guard(dummy_outcome);
        if (hide_datums)
            datum_guard.hide(src_mdl);
        const auto tr_hide = std::chrono::duration_cast<std::chrono::milliseconds>(
                                 std::chrono::steady_clock::now() - tr0)
                                 .count();

        std::vector<std::string> view_names;
        if (mode == "single") {
            view_names.push_back(req.value("view", "iso"));
        } else {
            view_names = {"front", "back", "left", "right", "top", "bottom"};
        }

        J per_view_ms = J::object();
        for (const auto &vname : view_names) {
            const auto tv0 = std::chrono::steady_clock::now();
            ProMatrix vm = {};
            if (!named_view_matrix(vname, vm))
                memcpy(vm, preview_isometric_view, sizeof(ProMatrix));
            fs::path img_path = out_dir / wide(vname + ".jpg");
            long long bytes = 0;
            std::string cerr;
            J step_ms;
            if (!capture_raster_view(src_mdl, rwin.win_id, vm, img_path.wstring(), w_in, h_in,
                                     bytes, cerr, false, &step_ms)) {
                return ctx.err("CAPABILITY_UNAVAILABLE",
                               "Render failed for view '" + vname + "': " + cerr,
                               "render_raster");
            }
            step_ms["total"] = std::chrono::duration_cast<std::chrono::milliseconds>(
                                   std::chrono::steady_clock::now() - tv0)
                                   .count();
            per_view_ms[vname] = std::move(step_ms);
            images.push_back({{"name", vname},
                              {"path", utf8(img_path.wstring())},
                              {"bytes", bytes}});
        }

        const auto tr_views = std::chrono::duration_cast<std::chrono::milliseconds>(
                                  std::chrono::steady_clock::now() - tr0)
                                  .count();
        datum_guard.restore();
        rwin.close();
        const auto tr_close = std::chrono::duration_cast<std::chrono::milliseconds>(
                                  std::chrono::steady_clock::now() - tr0)
                                  .count();

        FastSummaryResult after_s = compute_fast_summary(src_mdl, &ctx.session);
        return ctx.ok({
            {"mode", mode},
            {"images", std::move(images)},
            {"model_contaminated", false},
            {"state_hash_before", before_s.state_hash},
            {"state_hash_after", after_s.state_hash},
            {"timings_ms",
             {{"bind", tr_bind},
              {"hide_datums", tr_hide - tr_bind},
              {"views_total", tr_views - tr_hide},
              {"close", tr_close - tr_views},
              {"per_view", std::move(per_view_ms)}}},
        });
    }

    // =========================================================================
    // Mode 3: True 3D cross-section via ProXSectionPlanarCreate + ProMdlCombStateCreate/Activate
    // Zero-pollution:
    //   - Parts run on an in-memory copy `_v2_sec_tmp` then ProWindowDelete + ProMdlErase.
    //   - Assemblies record active combined state, restore it before deleting temporary state & xsec.
    // =========================================================================
    if (mode == "section") {
        ctx.set_stage("render_section_setup");
        ProMdlType mt = PRO_MDL_PART;
        ProMdlTypeGet(src_mdl, &mt);
        if (mt != PRO_MDL_PART && mt != PRO_MDL_ASSEMBLY)
            return ctx.err("VALIDATION_ERROR",
                           "3D section render only supports part or assembly models.");

        ProMdl work_mdl = src_mdl;
        bool using_mem_copy = false;
        if (mt == PRO_MDL_PART) {
            // Erase any stale _v2_sec_tmp before copying
            ProMdlName tmp_name = L"_v2_sec_tmp";
            ProMdl stale = nullptr;
            if (ProMdlnameInit(tmp_name, PRO_MDLFILE_PART, &stale) == PRO_TK_NO_ERROR && stale) {
                int sw = -1;
                if (ProMdlWindowGet(stale, &sw) == PRO_TK_NO_ERROR && sw >= 0)
                    ProWindowDelete(sw);
                ProMdlErase(stale);
            }
            ProError cerr = ProMdlnameCopy(src_mdl, tmp_name, &work_mdl);
            if (cerr == PRO_TK_NO_ERROR && work_mdl) {
                using_mem_copy = true;
            } else {
                work_mdl = src_mdl;
            }
        }

        // Cleanup lambda guaranteed to execute on exit
        auto cleanup_copy = [&]() {
            if (using_mem_copy && work_mdl) {
                int tw = -1;
                if (ProMdlWindowGet(work_mdl, &tw) == PRO_TK_NO_ERROR && tw >= 0)
                    ProWindowDelete(tw);
                ProMdlErase(work_mdl);
                work_mdl = nullptr;
            }
        };

        // Determine requested section planes (default: X, Y, Z through bounding-box center)
        J planes_req = J::array();
        if (req.contains("section_planes") && req["section_planes"].is_array() &&
            !req["section_planes"].empty()) {
            planes_req = req["section_planes"];
        } else {
            planes_req = J::array({
                {{"axis", "x"}, {"auto_center", true}, {"flip", false}},
                {{"axis", "y"}, {"auto_center", true}, {"flip", false}},
                {{"axis", "z"}, {"auto_center", true}, {"flip", false}},
            });
        }

        // Compute active solid geometry bounding box in native units
        ProSolid work_solid = static_cast<ProSolid>(work_mdl);
        Pro3dPnt box[2] = {};
        double bbox_center_native[3] = {0, 0, 0};
        if (compute_solid_geom_outline(work_mdl, box)) {
            for (int k = 0; k < 3; ++k)
                bbox_center_native[k] = 0.5 * (box[0][k] + box[1][k]);
        }
        double mm_scale = before_s.mm_scale > 0.0 ? before_s.mm_scale : 1.0;

        // Collect datum planes on work_mdl
        DatumCollectCtx dctx;
        dctx.mdl = work_mdl;
        ProSolidFeatVisit(work_solid, collect_datum_feat_cb, nullptr, &dctx);

        // Bind render window BEFORE ProCombstateActivate (SDK requires active top model window!)
        ScopedInstantViewGuard instant_view_guard;
        ScopedRenderWindow rwin;
        std::string werr;
        ProError wcode = PRO_TK_NO_ERROR;
        if (!rwin.bind(work_mdl, werr, wcode)) {
            cleanup_copy();
            return ctx.err("CAPABILITY_UNAVAILABLE", werr, "render_section_window",
                           static_cast<int>(wcode));
        }

        PreviewStepOutcome dummy_outcome;
        PreviewDatumDisplayGuard datum_guard(dummy_outcome);
        if (hide_datums)
            datum_guard.hide(work_mdl);

        // Record original active combined state for in-place assembly restoration
        ProCombstate orig_cs = {};
        bool had_orig_cs =
            (!using_mem_copy && ProCombstateActiveGet(work_solid, &orig_cs) == PRO_TK_NO_ERROR);

        // Track a neutral/unclipped fallback combined state if assembly had no active state
        ProCombstate *existing_cs_arr = nullptr;
        int existing_cs_cnt = 0;
        if (!using_mem_copy && !had_orig_cs) {
            if (ProMdlCombstatesGet(work_solid, &existing_cs_arr) == PRO_TK_NO_ERROR &&
                existing_cs_arr) {
                ProArraySizeGet(reinterpret_cast<ProArray>(existing_cs_arr), &existing_cs_cnt);
            }
        }

        // Optional exclude_parts for assemblies: collect real ProSelection array for ProXSectionPlanarCreate!
        std::set<std::wstring> exclude_upper;
        if (req.contains("exclude_parts") && req["exclude_parts"].is_array()) {
            for (const auto &ep : req["exclude_parts"]) {
                if (ep.is_string()) {
                    std::wstring norm = strip_name_ext_upper(wide(ep.get<std::string>()));
                    if (!norm.empty())
                        exclude_upper.insert(std::move(norm));
                }
            }
        }
        ProSelection *exclude_arr = nullptr;
        int excluded_count = 0;
        if (mt == PRO_MDL_ASSEMBLY && !exclude_upper.empty()) {
            XsecExcludeCollector exc;
            exc.root_asm = work_solid;
            exc.exclude_upper = &exclude_upper;
            ProSolidFeatVisit(work_solid, collect_xsec_exclude_cb, nullptr, &exc);
            if (!exc.selections.empty()) {
                if (ProArrayAlloc(static_cast<int>(exc.selections.size()), sizeof(ProSelection), 1,
                                  reinterpret_cast<ProArray *>(&exclude_arr)) == PRO_TK_NO_ERROR &&
                    exclude_arr) {
                    for (size_t ei = 0; ei < exc.selections.size(); ++ei)
                        exclude_arr[ei] = exc.selections[ei];
                    excluded_count = static_cast<int>(exc.selections.size());
                } else {
                    for (auto &s : exc.selections)
                        ProSelectionFree(&s);
                }
            }
        }
        auto free_exclude_arr = [&]() {
            if (exclude_arr) {
                for (int ei = 0; ei < excluded_count; ++ei) {
                    if (exclude_arr[ei])
                        ProSelectionFree(&exclude_arr[ei]);
                }
                ProArrayFree(reinterpret_cast<ProArray *>(&exclude_arr));
                exclude_arr = nullptr;
                excluded_count = 0;
            }
        };

        int plane_idx = 0;
        for (const auto &pdef : planes_req) {
            ++plane_idx;
            std::string axis_str = pdef.value("axis", "x");
            std::transform(axis_str.begin(), axis_str.end(), axis_str.begin(),
                           [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
            int axis_idx = (axis_str == "y") ? 1 : (axis_str == "z") ? 2 : 0;
            bool flip = pdef.value("flip", false);
            bool has_explicit_offset =
                pdef.contains("offset_mm") && pdef["offset_mm"].is_number();
            bool auto_center = pdef.value("auto_center", !has_explicit_offset);
            double target_coord_native =
                auto_center ? bbox_center_native[axis_idx]
                            : (pdef.value("offset_mm", 0.0) / mm_scale);

            double want_n[3] = {axis_idx == 0 ? 1.0 : 0.0, axis_idx == 1 ? 1.0 : 0.0,
                                axis_idx == 2 ? 1.0 : 0.0};

            // Find an existing datum plane parallel to axis_idx
            const DatumPlaneInfo *base_plane = nullptr;
            for (const auto &dp : dctx.planes) {
                double dotv = dp.normal[0] * want_n[0] + dp.normal[1] * want_n[1] +
                              dp.normal[2] * want_n[2];
                if (std::fabs(dotv) > 0.999) {
                    base_plane = &dp;
                    break;
                }
            }
            if (!base_plane)
                continue;

            double base_dot = base_plane->normal[0] * want_n[0] +
                              base_plane->normal[1] * want_n[1] +
                              base_plane->normal[2] * want_n[2];
            double base_coord = base_plane->origin[axis_idx];
            double delta_native = (target_coord_native - base_coord) * (base_dot >= 0.0 ? 1.0 : -1.0);

            int cut_surf_id = base_plane->surf_id;
            int temp_plane_feat_id = -1;
            double cut_normal[3] = {base_plane->normal[0], base_plane->normal[1],
                                    base_plane->normal[2]};

            if (std::fabs(delta_native) > 0.01 / mm_scale) {
                std::wstring pname = L"V2_SEC_PLN_" + std::to_wstring(plane_idx);
                int new_sid = create_temp_offset_plane(work_mdl, base_plane->surf_id, delta_native,
                                                       pname.c_str(), temp_plane_feat_id);
                if (new_sid >= 0)
                    cut_surf_id = new_sid;
            }

            // Re-read the exact plane geometric normal & orientation of the actual cutting surface!
            double cut_geom_e3[3] = {cut_normal[0], cut_normal[1], cut_normal[2]};
            int cut_orient = 1;
            {
                ProSurface cut_srf = nullptr;
                if (ProSurfaceInit(work_solid, cut_surf_id, &cut_srf) == PRO_TK_NO_ERROR &&
                    cut_srf) {
                    ProGeomitemdata *cgd = nullptr;
                    if (ProSurfaceDataGet(cut_srf, &cgd) == PRO_TK_NO_ERROR && cgd &&
                        cgd->data.p_surface_data &&
                        cgd->data.p_surface_data->type == PRO_SRF_PLANE) {
                        const auto &cpl = cgd->data.p_surface_data->srf_shape.plane;
                        cut_orient =
                            (cgd->data.p_surface_data->orient == PRO_SURF_ORIENT_IN) ? -1 : 1;
                        double cl = std::sqrt(cpl.e3[0] * cpl.e3[0] + cpl.e3[1] * cpl.e3[1] +
                                              cpl.e3[2] * cpl.e3[2]);
                        if (cl > 1e-9) {
                            for (int k = 0; k < 3; ++k) {
                                cut_geom_e3[k] = cpl.e3[k] / cl;
                                cut_normal[k] = cut_geom_e3[k] * static_cast<double>(cut_orient);
                            }
                        }
                    }
                    if (cgd)
                        ProGeomitemdataFree(&cgd);
                }
            }

            ProModelitem cut_mi = {};
            ProModelitemInit(work_mdl, cut_surf_id, PRO_SURFACE, &cut_mi);
            ProSelection cut_sel = nullptr;
            ProSelectionAlloc(nullptr, &cut_mi, &cut_sel);

            std::wstring xsec_wname = L"V2XSEC_" + std::to_wstring(plane_idx);
            ProMdlName xsec_name = {};
            wcscpy_s(xsec_name, PRO_MDLNAME_SIZE, xsec_wname.c_str());

            // Keep ProXSectionPlanarCreate flip=0 so clip_opt alone controls which half is clipped
            // (avoids double-flip cancellation when flip=true). Pass real exclude_arr when provided!
            ProXsecMdlname r_xsec = nullptr;
            ProError xerr = ProXSectionPlanarCreate(
                work_solid, xsec_name, cut_sel, PRO_XSECTYPE_MODEL, nullptr, 0,
                PRO_XSEC_MODEL_EXCLUDE, exclude_arr, nullptr, &r_xsec);
            if (cut_sel)
                ProSelectionFree(&cut_sel);

            if (xerr != PRO_TK_NO_ERROR) {
                if (temp_plane_feat_id >= 0)
                    delete_temp_feature(work_solid, temp_plane_feat_id);
                continue;
            }

            ProXsec xsec_handle = {};
            wcscpy_s(xsec_handle.xsec_name, PRO_NAME_SIZE, xsec_wname.c_str());
            xsec_handle.solid_owner = work_solid;

            int xsec_flip = 1;
            ProXsecFlipGet(&xsec_handle, &xsec_flip);

            ProModelitem xsec_mi = {};
            ProError xmi_err = ProXsecAsModelitemGet(&xsec_handle, &xsec_mi);
            if (xmi_err == PRO_TK_NO_ERROR) {
                ProModelitem *ref_arr = nullptr;
                ProArrayAlloc(1, sizeof(ProModelitem), 1, reinterpret_cast<ProArray *>(&ref_arr));
                ref_arr[0] = xsec_mi;

                std::wstring cs_wname = L"V2CS_" + std::to_wstring(plane_idx);
                ProName cs_name = {};
                wcscpy_s(cs_name, PRO_NAME_SIZE, cs_wname.c_str());

                ProCombstate cs = {};
                ProCrossecClipOpt clip_opt = flip ? PRO_VIS_OPT_BACK : PRO_VIS_OPT_FRONT;
                ProError cserr =
                    ProMdlCombStateCreate(work_solid, cs_name, ref_arr, clip_opt, PRO_B_FALSE, &cs);
                ProArrayFree(reinterpret_cast<ProArray *>(&ref_arr));

                if (cserr == PRO_TK_NO_ERROR) {
                    ProError act_err = ProCombstateActivate(&cs);
                    if (act_err == PRO_TK_NO_ERROR) {
                        // Place camera strictly on the REMOVED/CLIPPED half-space side so it looks
                        // directly INTO the exposed cross-section cut face and internal cavity.
                        // Live Creo 12.4 verification: PRO_VIS_OPT_FRONT removes the -cut_normal side
                        // when xsec_flip==1 (and +cut_normal when PRO_VIS_OPT_BACK).
                        double clip_sign = flip ? 1.0 : -1.0;
                        double flip_sign = (xsec_flip < 0) ? -1.0 : 1.0;
                        double n_cam[3] = {cut_normal[0] * clip_sign * flip_sign,
                                           cut_normal[1] * clip_sign * flip_sign,
                                           cut_normal[2] * clip_sign * flip_sign};
                        // Gentle 3/4 tilt (~22 deg) keeps cut face fully unoccluded while showing 3D cavity depth
                        double eye[3] = {n_cam[0] * 0.92 + (axis_idx == 0 ? 0.0 : 0.28),
                                         n_cam[1] * 0.92 + (axis_idx == 1 ? 0.0 : 0.24),
                                         n_cam[2] * 0.92 + (axis_idx == 2 ? 0.0 : 0.28)};
                        double up[3] = {0.0, axis_idx == 1 ? 0.0 : 1.0, axis_idx == 1 ? -1.0 : 0.0};
                        ProMatrix vm = {};
                        build_view_matrix(eye, up, vm);

                        std::string label = "section_" + axis_str;
                        if (planes_req.size() > 3 || has_explicit_offset)
                            label += "_" + std::to_string(plane_idx);
                        fs::path img_path = out_dir / wide(label + ".jpg");
                        long long bytes = 0;
                        std::string rerr;
                        if (capture_raster_view(work_mdl, rwin.win_id, vm, img_path.wstring(), w_in,
                                                h_in, bytes, rerr, true)) {
                            images.push_back({{"name", label},
                                              {"axis", axis_str},
                                              {"offset_mm", std::round(target_coord_native * mm_scale *
                                                                       1000.0) /
                                                                1000.0},
                                              {"cut_orient", cut_orient},
                                              {"xsec_flip", xsec_flip},
                                              {"path", utf8(img_path.wstring())},
                                              {"bytes", bytes}});
                        }
                    }

                    // Deactivate & delete temporary combined state cleanly when in-place (assembly)
                    if (!using_mem_copy) {
                        if (had_orig_cs) {
                            ProCombstateActivate(&orig_cs);
                        } else if (existing_cs_arr && existing_cs_cnt > 0) {
                            ProCombstateActivate(&existing_cs_arr[0]);
                        }
                        ProCombstateDelete(&cs);
                    }
                }
            }

            if (!using_mem_copy) {
                ProXsecDelete(&xsec_handle);
                if (temp_plane_feat_id >= 0)
                    delete_temp_feature(work_solid, temp_plane_feat_id);
            }
            if (r_xsec)
                ProXsecMdlnameFree(&r_xsec);
        }

        const int final_excluded_count = excluded_count;
        free_exclude_arr();
        if (existing_cs_arr)
            ProArrayFree(reinterpret_cast<ProArray *>(&existing_cs_arr));

        datum_guard.restore();
        rwin.close();
        cleanup_copy();

        if (images.empty()) {
            return ctx.err("REGEN_FAILED",
                           "No 3D section images were produced (model may lack datum planes).",
                           "render_section");
        }

        FastSummaryResult after_s = compute_fast_summary(src_mdl, &ctx.session);
        return ctx.ok({
            {"mode", "section"},
            {"used_memory_copy", using_mem_copy},
            {"excluded_parts_count", final_excluded_count},
            {"images", std::move(images)},
            {"model_contaminated", before_s.state_hash != after_s.state_hash},
            {"state_hash_before", before_s.state_hash},
            {"state_hash_after", after_s.state_hash},
        });
    }

    return ctx.err("VALIDATION_ERROR", "Unsupported render mode: " + mode);
}

} // namespace creov2
