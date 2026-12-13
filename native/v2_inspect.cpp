// v2_inspect.cpp - v2_ping, v2_session, v2_fast_inspect (L1/L2/L3 + BVH cache).
#include "pch.h"
#include "v2_context.h"
#include "generic_internal.h"
#include <ProFit.h>
#include <ProContour.h>
#include <ProDimension.h>

#include <unordered_set>

namespace creov2 {

namespace {

uint64_t fnv1a_update(uint64_t h, const void *data, size_t len) noexcept {
    const auto *p = static_cast<const uint8_t *>(data);
    for (size_t i = 0; i < len; ++i) {
        h ^= static_cast<uint64_t>(p[i]);
        h *= 1099511628211ULL;
    }
    return h;
}

uint64_t fnv1a_str(uint64_t h, const std::string &s) noexcept {
    return fnv1a_update(h, s.data(), s.size());
}

std::string hex64(uint64_t v) {
    char buf[17] = {};
    sprintf_s(buf, "%016llx", static_cast<unsigned long long>(v));
    return std::string(buf);
}

std::string mdl_type_str(ProMdlType t) {
    switch (t) {
    case PRO_MDL_PART:
        return "part";
    case PRO_MDL_ASSEMBLY:
        return "assembly";
    case PRO_MDL_DRAWING:
        return "drawing";
    default:
        return "other";
    }
}

std::string surface_type_str(ProSrftype t) {
    switch (t) {
    case PRO_SRF_PLANE:
        return "plane";
    case PRO_SRF_CYL:
        return "cylinder";
    case PRO_SRF_CONE:
        return "cone";
    case PRO_SRF_TORUS:
        return "torus";
    case PRO_SRF_SPL:
        return "spline";
    case PRO_SRF_FIL:
        return "fillet";
    case PRO_SRF_RUL:
        return "ruled";
    case PRO_SRF_REV:
        return "revolve";
    case PRO_SRF_TABCYL:
        return "tabcyl";
    case PRO_SRF_B_SPL:
        return "bspline";
    case PRO_SRF_CYL_SPL:
        return "cyl_spline";
    default:
        return "surface_" + std::to_string(static_cast<int>(t));
    }
}

std::string curve_type_str(ProEnttype t) {
    switch (t) {
    case PRO_ENT_LINE:
        return "line";
    case PRO_ENT_ARC:
        return "arc";
    case PRO_ENT_CIRCLE:
        return "circle";
    case PRO_ENT_SPLINE:
        return "spline";
    case PRO_ENT_B_SPLINE:
        return "bspline";
    case PRO_ENT_ELLIPSE:
        return "ellipse";
    default:
        return "curve_" + std::to_string(static_cast<int>(t));
    }
}

std::string feat_status_str(ProFeatStatus fs) {
    switch (fs) {
    case PRO_FEAT_ACTIVE:
        return "active";
    case PRO_FEAT_INACTIVE:
        return "inactive";
    case PRO_FEAT_FAMTAB_SUPPRESSED:
    case PRO_FEAT_SIMP_REP_SUPPRESSED:
    case PRO_FEAT_PROG_SUPPRESSED:
    case PRO_FEAT_SUPPRESSED:
        return "suppressed";
    case PRO_FEAT_UNREGENERATED:
        return "failed";
    default:
        return "status_" + std::to_string(static_cast<int>(fs));
    }
}

double unit_scale_to_mm(const std::wstring &len_unit) {
    if (len_unit == L"mm")
        return 1.0;
    if (len_unit == L"cm")
        return 10.0;
    if (len_unit == L"m")
        return 1000.0;
    if (len_unit == L"in" || len_unit == L"inch")
        return 25.4;
    if (len_unit == L"ft")
        return 304.8;
    return 1.0;
}

bool ray_aabb_intersect(const double orig[3], const double inv_dir[3], const Aabb3 &b,
                        double max_t) noexcept {
    double tmin = 0.0;
    double tmax = max_t;
    for (int i = 0; i < 3; ++i) {
        double t1 = (b.lo[i] - orig[i]) * inv_dir[i];
        double t2 = (b.hi[i] - orig[i]) * inv_dir[i];
        if (t1 > t2)
            std::swap(t1, t2);
        if (t1 > tmin) tmin = t1;
        if (t2 < tmax) tmax = t2;
        if (tmax < tmin)
            return false;
    }
    return true;
}

bool ray_triangle_hit_t(const double orig[3], const double dir[3], const TopoTri &tri,
                        double max_t, double &out_t) noexcept {
    constexpr double kEps = 1e-9;
    double e1[3] = {tri.v1[0] - tri.v0[0], tri.v1[1] - tri.v0[1], tri.v1[2] - tri.v0[2]};
    double e2[3] = {tri.v2[0] - tri.v0[0], tri.v2[1] - tri.v0[1], tri.v2[2] - tri.v0[2]};
    double h[3] = {dir[1] * e2[2] - dir[2] * e2[1], dir[2] * e2[0] - dir[0] * e2[2],
                   dir[0] * e2[1] - dir[1] * e2[0]};
    double a = e1[0] * h[0] + e1[1] * h[1] + e1[2] * h[2];
    if (std::fabs(a) < kEps)
        return false;
    double f = 1.0 / a;
    double s[3] = {orig[0] - tri.v0[0], orig[1] - tri.v0[1], orig[2] - tri.v0[2]};
    double u = f * (s[0] * h[0] + s[1] * h[1] + s[2] * h[2]);
    if (u < 0.0 || u > 1.0)
        return false;
    double q[3] = {s[1] * e1[2] - s[2] * e1[1], s[2] * e1[0] - s[0] * e1[2],
                   s[0] * e1[1] - s[1] * e1[0]};
    double v = f * (dir[0] * q[0] + dir[1] * q[1] + dir[2] * q[2]);
    if (v < 0.0 || u + v > 1.0)
        return false;
    double t = f * (e2[0] * q[0] + e2[1] * q[1] + e2[2] * q[2]);
    if (t > 1e-4 && t < max_t) {
        out_t = t;
        return true;
    }
    return false;
}

double point_triangle_dist_sq(const double p[3], const double a[3], const double b[3],
                              const double c[3]) noexcept {
    // Christer Ericson, "Real-Time Collision Detection" ClosestPtPointTriangle
    double ab[3] = {b[0] - a[0], b[1] - a[1], b[2] - a[2]};
    double ac[3] = {c[0] - a[0], c[1] - a[1], c[2] - a[2]};
    double ap[3] = {p[0] - a[0], p[1] - a[1], p[2] - a[2]};
    auto dot3 = [](const double u[3], const double v[3]) {
        return u[0] * v[0] + u[1] * v[1] + u[2] * v[2];
    };
    auto dsq = [&](double qx, double qy, double qz) {
        double dx = p[0] - qx, dy = p[1] - qy, dz = p[2] - qz;
        return dx * dx + dy * dy + dz * dz;
    };

    double d1 = dot3(ab, ap);
    double d2 = dot3(ac, ap);
    if (d1 <= 0.0 && d2 <= 0.0)
        return dsq(a[0], a[1], a[2]);

    double bp[3] = {p[0] - b[0], p[1] - b[1], p[2] - b[2]};
    double d3 = dot3(ab, bp);
    double d4 = dot3(ac, bp);
    if (d3 >= 0.0 && d4 <= d3)
        return dsq(b[0], b[1], b[2]);

    double vc = d1 * d4 - d3 * d2;
    if (vc <= 0.0 && d1 >= 0.0 && d3 <= 0.0) {
        double v = d1 / (d1 - d3);
        return dsq(a[0] + v * ab[0], a[1] + v * ab[1], a[2] + v * ab[2]);
    }

    double cp[3] = {p[0] - c[0], p[1] - c[1], p[2] - c[2]};
    double d5 = dot3(ab, cp);
    double d6 = dot3(ac, cp);
    if (d6 >= 0.0 && d5 <= d6)
        return dsq(c[0], c[1], c[2]);

    double vb = d5 * d2 - d1 * d6;
    if (vb <= 0.0 && d2 >= 0.0 && d6 <= 0.0) {
        double w = d2 / (d2 - d6);
        return dsq(a[0] + w * ac[0], a[1] + w * ac[1], a[2] + w * ac[2]);
    }

    double va = d3 * d6 - d5 * d4;
    if (va <= 0.0 && (d4 - d3) >= 0.0 && (d5 - d6) >= 0.0) {
        double w = (d4 - d3) / ((d4 - d3) + (d5 - d6));
        return dsq(b[0] + w * (c[0] - b[0]), b[1] + w * (c[1] - b[1]), b[2] + w * (c[2] - b[2]));
    }

    double denom = 1.0 / (va + vb + vc);
    double v = vb * denom;
    double w = vc * denom;
    return dsq(a[0] + ab[0] * v + ac[0] * w, a[1] + ab[1] * v + ac[1] * w,
               a[2] + ab[2] * v + ac[2] * w);
}

struct L1FeatAccum {
    FastSummaryResult *res = nullptr;
    uint64_t digest = 14695981039346656037ULL;
};

ProError l1_feat_visit_cb(ProFeature *f, ProError status, ProAppData data) {
    if (status != PRO_TK_NO_ERROR)
        return PRO_TK_NO_ERROR;
    auto *acc = static_cast<L1FeatAccum *>(data);
    ProFeattype ft = PRO_FEAT_FIRST_FEAT;
    ProFeatStatus fs = PRO_FEAT_INVALID;
    ProBoolean inc = PRO_B_FALSE;
    ProFeatureTypeGet(f, &ft);
    ProFeatureStatusGet(f, &fs);
    ProFeatureIsIncomplete(f, &inc);

    acc->res->features_total++;
    if (fs == PRO_FEAT_ACTIVE) {
        acc->res->features_active++;
    } else if (fs == PRO_FEAT_SUPPRESSED || fs == PRO_FEAT_FAMTAB_SUPPRESSED ||
               fs == PRO_FEAT_SIMP_REP_SUPPRESSED || fs == PRO_FEAT_PROG_SUPPRESSED) {
        acc->res->features_suppressed++;
    } else if (fs == PRO_FEAT_UNREGENERATED) {
        acc->res->features_failed++;
    }
    if (inc == PRO_B_TRUE) {
        acc->res->features_incomplete++;
    }

    const char *known_cstr = feat_type_name_cstr(static_cast<int>(ft));
    std::string tname = known_cstr ? std::string(known_cstr) : feat_type_name(static_cast<int>(ft));
    if (tname == "other")
        acc->res->other_feature_count++;
    acc->res->feature_type_counts[tname]++;

    int triple[3] = {f->id, static_cast<int>(ft), static_cast<int>(fs)};
    acc->digest = fnv1a_update(acc->digest, triple, sizeof(triple));
    return PRO_TK_NO_ERROR;
}

// L2 tree feature collector
struct L2DimVisitCtx {
    J dims = J::array();
};

ProError l2_dim_cb(ProDimension *d, ProError status, ProAppData data) {
    if (status != PRO_TK_NO_ERROR)
        return PRO_TK_NO_ERROR;
    auto *ctx = static_cast<L2DimVisitCtx *>(data);
    double val = 0.0;
    if (ProDimensionValueGet(d, &val) == PRO_TK_NO_ERROR) {
        ProName sym = {};
        ProDimensionSymbolGet(d, sym);
        ctx->dims.push_back({{"id", d->id}, {"symbol", utf8(sym)}, {"value", val}});
    }
    return PRO_TK_NO_ERROR;
}

struct L2FeatCollector {
    bool include_dims = false;
    bool include_deps = false;
    std::string type_filter;
    std::string status_filter;
    int offset = 0;
    int limit = 50;
    int matched_total = 0;
    J items = J::array();
};

ProError l2_feat_visit_cb(ProFeature *f, ProError status, ProAppData data) {
    if (status != PRO_TK_NO_ERROR)
        return PRO_TK_NO_ERROR;
    auto *col = static_cast<L2FeatCollector *>(data);
    ProFeattype ft = PRO_FEAT_FIRST_FEAT;
    ProFeatStatus fs = PRO_FEAT_INVALID;
    ProBoolean inc = PRO_B_FALSE;
    ProFeatureTypeGet(f, &ft);
    ProFeatureStatusGet(f, &fs);
    ProFeatureIsIncomplete(f, &inc);

    std::string tname = feat_type_name(static_cast<int>(ft));
    std::string sname = feat_status_str(fs);

    if (!col->type_filter.empty() && tname != col->type_filter)
        return PRO_TK_NO_ERROR;
    if (!col->status_filter.empty() && sname != col->status_filter)
        return PRO_TK_NO_ERROR;

    int idx = col->matched_total++;
    if (idx < col->offset || static_cast<int>(col->items.size()) >= col->limit)
        return PRO_TK_NO_ERROR;

    ProName fname = {};
    std::string name_utf8;
    if (ProModelitemNameGet(f, fname) == PRO_TK_NO_ERROR)
        name_utf8 = utf8(fname);

    J item = {
        {"id", f->id},
        {"name", name_utf8},
        {"type_id", static_cast<int>(ft)},
        {"type_name", tname},
        {"status", sname},
        {"incomplete", inc == PRO_B_TRUE},
        {"suppressed", sname == "suppressed"},
    };
    if (col->include_dims) {
        L2DimVisitCtx dctx;
        ProFeatureDimensionVisit(f, l2_dim_cb, nullptr, &dctx);
        item["dims"] = std::move(dctx.dims);
    }
    if (col->include_deps) {
        int *parents = nullptr;
        int pcount = 0;
        J parr = J::array();
        if (ProFeatureParentsGet(f, &parents, &pcount) == PRO_TK_NO_ERROR && parents) {
            for (int i = 0; i < pcount; ++i)
                parr.push_back(parents[i]);
            ProArrayFree(reinterpret_cast<ProArray *>(&parents));
        }
        item["parents"] = std::move(parr);
    }
    col->items.push_back(std::move(item));
    return PRO_TK_NO_ERROR;
}

// L3 topology collectors
struct TopoBuildCtx {
    ProMdl mdl = nullptr;
    ProSurface current_surf = nullptr;
    int current_surf_id = -1;
    int current_surf_feat_id = -1;
    bool current_surf_has_normal = false;
    double current_surf_normal[3] = {0, 0, 0};
    double scale = 1.0;
    bool collect_edges = true;
    bool compute_surface_area = true;
    bool compute_feat_names = true;
    ModelTopologyEntry *entry = nullptr;
    std::unordered_map<int, size_t> edge_index_by_id;
};

constexpr double kPi = 3.14159265358979323846;

ProError topo_edge_cb(ProEdge edge, ProError status, ProAppData data) {
    if (status != PRO_TK_NO_ERROR)
        return PRO_TK_NO_ERROR;
    auto *ctx = static_cast<TopoBuildCtx *>(data);
    int eid = -1;
    if (ProEdgeIdGet(edge, &eid) != PRO_TK_NO_ERROR || eid < 0)
        return PRO_TK_NO_ERROR;
    auto it = ctx->edge_index_by_id.find(eid);
    if (it != ctx->edge_index_by_id.end()) {
        TopoEdge &existing = ctx->entry->edges[it->second];
        if (ctx->current_surf_id >= 0 && existing.adj_surf_ids[0] != ctx->current_surf_id &&
            existing.adj_surf_ids[1] < 0) {
            existing.adj_surf_ids[1] = ctx->current_surf_id;
            existing.adj_feat_ids[1] = ctx->current_surf_feat_id;
            existing.adj_has_normal[1] = ctx->current_surf_has_normal;
            if (ctx->current_surf_has_normal) {
                memcpy(existing.adj_normals[1], ctx->current_surf_normal,
                       sizeof(existing.adj_normals[1]));
            }
        }
        return PRO_TK_NO_ERROR;
    }

    TopoEdge te;
    te.id = eid;
    te.adj_surf_ids[0] = ctx->current_surf_id;
    te.adj_feat_ids[0] = ctx->current_surf_feat_id;
    te.adj_has_normal[0] = ctx->current_surf_has_normal;
    if (ctx->current_surf_has_normal)
        memcpy(te.adj_normals[0], ctx->current_surf_normal, sizeof(te.adj_normals[0]));

    ProGeomitem gi = {};
    if (ProModelitemInit(ctx->mdl, eid, PRO_EDGE, &gi) == PRO_TK_NO_ERROR) {
        ProFeature owner_feat = {};
        if (ProGeomitemFeatureGet(&gi, &owner_feat) == PRO_TK_NO_ERROR)
            te.feature_id = owner_feat.id;
    }

    // Single ProEdgeDataGet yields curve_type + analytic length + exact local geometry (saves 2 RPCs/edge!)
    bool got_analytic_len = false;
    ProGeomitemdata *gdata = nullptr;
    if (ProEdgeDataGet(edge, &gdata) == PRO_TK_NO_ERROR && gdata && gdata->data.p_curve_data) {
        const ProCurvedata *cd = gdata->data.p_curve_data;
        const ProEnttype et = static_cast<ProEnttype>(cd->line.type);
        te.curve_type = curve_type_str(et);
        if (et == PRO_ENT_LINE) {
            te.geom_kind = TopoEdge::kLine;
            te.has_segment = true;
            for (int k = 0; k < 3; ++k) {
                te.end1[k] = cd->line.end1[k] * ctx->scale;
                te.end2[k] = cd->line.end2[k] * ctx->scale;
                te.midpoint[k] = 0.5 * (te.end1[k] + te.end2[k]);
            }
            double dx = te.end2[0] - te.end1[0];
            double dy = te.end2[1] - te.end1[1];
            double dz = te.end2[2] - te.end1[2];
            te.length_mm = std::sqrt(dx * dx + dy * dy + dz * dz);
            got_analytic_len = true;
            te.bbox.expand(te.end1[0], te.end1[1], te.end1[2]);
            te.bbox.expand(te.end2[0], te.end2[1], te.end2[2]);
        } else if (et == PRO_ENT_ARC) {
            te.geom_kind = TopoEdge::kArc;
            te.radius_mm = cd->arc.radius * ctx->scale;
            for (int k = 0; k < 3; ++k) {
                te.center[k] = cd->arc.origin[k] * ctx->scale;
                te.axis_v1[k] = cd->arc.vector1[k];
                te.axis_v2[k] = cd->arc.vector2[k];
            }
            te.plane_normal[0] = te.axis_v1[1] * te.axis_v2[2] - te.axis_v1[2] * te.axis_v2[1];
            te.plane_normal[1] = te.axis_v1[2] * te.axis_v2[0] - te.axis_v1[0] * te.axis_v2[2];
            te.plane_normal[2] = te.axis_v1[0] * te.axis_v2[1] - te.axis_v1[1] * te.axis_v2[0];
            te.start_angle = cd->arc.start_angle;
            te.end_angle = cd->arc.end_angle;
            double span = te.end_angle - te.start_angle;
            if (span < 0.0)
                span += 2.0 * kPi;
            if (span > 2.0 * kPi)
                span = 2.0 * kPi;
            te.length_mm = te.radius_mm * span;
            got_analytic_len = true;
            double mid_ang = te.start_angle + 0.5 * span;
            for (int k = 0; k < 3; ++k) {
                te.midpoint[k] = te.center[k] + te.radius_mm * (std::cos(mid_ang) * te.axis_v1[k] +
                                                                std::sin(mid_ang) * te.axis_v2[k]);
            }
            double r = te.radius_mm;
            te.bbox.expand(te.center[0] - r, te.center[1] - r, te.center[2] - r);
            te.bbox.expand(te.center[0] + r, te.center[1] + r, te.center[2] + r);
        } else if (et == PRO_ENT_CIRCLE) {
            te.geom_kind = TopoEdge::kCircle;
            te.radius_mm = cd->circle.radius * ctx->scale;
            for (int k = 0; k < 3; ++k) {
                te.center[k] = cd->circle.center[k] * ctx->scale;
                te.plane_normal[k] = cd->circle.norm_axis_unit_vect[k];
                te.midpoint[k] = te.center[k];
            }
            te.length_mm = 2.0 * kPi * te.radius_mm;
            got_analytic_len = true;
            double r = te.radius_mm;
            te.bbox.expand(te.center[0] - r, te.center[1] - r, te.center[2] - r);
            te.bbox.expand(te.center[0] + r, te.center[1] + r, te.center[2] + r);
        }
        ProGeomitemdataFree(&gdata);
    }

    if (!got_analytic_len) {
        double len = 0.0;
        if (ProEdgeLengthEval(edge, &len) == PRO_TK_NO_ERROR && std::isfinite(len))
            te.length_mm = len * ctx->scale;
    }

    // Fallback for spline/general edges: 3 cheap sample points (0.0, 0.5, 1.0) only!
    if (!te.bbox.valid()) {
        double ts[3] = {0.0, 0.5, 1.0};
        for (int i = 0; i < 3; ++i) {
            ProVector pt = {};
            if (ProEdgeXyzdataEval(edge, ts[i], pt, nullptr, nullptr, nullptr) == PRO_TK_NO_ERROR) {
                double px = pt[0] * ctx->scale, py = pt[1] * ctx->scale, pz = pt[2] * ctx->scale;
                te.bbox.expand(px, py, pz);
                if (i == 1) {
                    te.midpoint[0] = px;
                    te.midpoint[1] = py;
                    te.midpoint[2] = pz;
                }
            }
        }
    }
    if (!te.bbox.valid()) {
        te.bbox.expand(0, 0, 0);
    }

    ctx->edge_index_by_id[eid] = ctx->entry->edges.size();
    ctx->entry->edges.push_back(std::move(te));
    ctx->entry->edge_boxes.push_back(ctx->entry->edges.back().bbox);
    return PRO_TK_NO_ERROR;
}

ProError topo_contour_cb(ProContour contour, ProError status, ProAppData data) {
    if (status != PRO_TK_NO_ERROR)
        return PRO_TK_NO_ERROR;
    auto *ctx = static_cast<TopoBuildCtx *>(data);
    ProContourEdgeVisit(ctx->current_surf, contour, topo_edge_cb, nullptr, ctx);
    return PRO_TK_NO_ERROR;
}

ProError topo_surface_cb(ProSurface surf, ProError status, ProAppData data) {
    if (status != PRO_TK_NO_ERROR)
        return PRO_TK_NO_ERROR;
    auto *ctx = static_cast<TopoBuildCtx *>(data);
    int sid = -1;
    if (ProSurfaceIdGet(surf, &sid) != PRO_TK_NO_ERROR || sid < 0)
        return PRO_TK_NO_ERROR;

    TopoSurface ts;
    ts.id = sid;
    if (ctx->compute_surface_area) {
        double area = 0.0;
        if (ProSurfaceAreaEval(surf, &area) == PRO_TK_NO_ERROR && std::isfinite(area))
            ts.area_mm2 = area * ctx->scale * ctx->scale;
    }

    ProGeomitem gi = {};
    if (ProModelitemInit(ctx->mdl, sid, PRO_SURFACE, &gi) == PRO_TK_NO_ERROR) {
        ProFeature feat = {};
        if (ProGeomitemFeatureGet(&gi, &feat) == PRO_TK_NO_ERROR) {
            ts.feature_id = feat.id;
            if (ctx->compute_feat_names) {
                ProName fn = {};
                if (ProModelitemNameGet(&feat, fn) == PRO_TK_NO_ERROR)
                    ts.feature_name = utf8(fn);
                ProFeattype ft = PRO_FEAT_FIRST_FEAT;
                if (ProFeatureTypeGet(&feat, &ft) == PRO_TK_NO_ERROR)
                    ts.feature_type = feat_type_name(static_cast<int>(ft));
            }
        }
    }

    ProGeomitemdata *gdata = nullptr;
    if (ProSurfaceDataGet(surf, &gdata) == PRO_TK_NO_ERROR && gdata && gdata->data.p_surface_data) {
        const ProSurfacedata *sd = gdata->data.p_surface_data;
        ts.type = surface_type_str(sd->type);
        ts.orient = (sd->orient == PRO_SURF_ORIENT_OUT) ? 1 : -1;
        double s = ctx->scale;
        ts.bbox.expand(sd->xyz_min[0] * s, sd->xyz_min[1] * s, sd->xyz_min[2] * s);
        ts.bbox.expand(sd->xyz_max[0] * s, sd->xyz_max[1] * s, sd->xyz_max[2] * s);

        if (sd->type == PRO_SRF_PLANE) {
            ts.has_normal = true;
            double sign = static_cast<double>(ts.orient);
            for (int k = 0; k < 3; ++k) {
                ts.normal[k] = sd->srf_shape.plane.e3[k] * sign;
                ts.origin[k] = sd->srf_shape.plane.origin[k] * s;
            }
        } else if (sd->type == PRO_SRF_CYL) {
            ts.has_axis = true;
            ts.radius_mm = sd->srf_shape.cylinder.radius * s;
            for (int k = 0; k < 3; ++k) {
                ts.axis[k] = sd->srf_shape.cylinder.e3[k];
                ts.origin[k] = sd->srf_shape.cylinder.origin[k] * s;
            }
        } else if (sd->type == PRO_SRF_CONE) {
            ts.has_axis = true;
            for (int k = 0; k < 3; ++k) {
                ts.axis[k] = sd->srf_shape.cone.e3[k];
                ts.origin[k] = sd->srf_shape.cone.origin[k] * s;
            }
        }
        ProGeomitemdataFree(&gdata);
    }
    if (!ts.bbox.valid())
        ts.bbox.expand(0, 0, 0);

    // Collect edges on this surface's contours only when requested
    if (ctx->collect_edges) {
        ctx->current_surf = surf;
        ctx->current_surf_id = ts.id;
        ctx->current_surf_feat_id = ts.feature_id;
        ctx->current_surf_has_normal = ts.has_normal;
        if (ts.has_normal)
            memcpy(ctx->current_surf_normal, ts.normal, sizeof(ctx->current_surf_normal));
        ProSurfaceContourVisit(surf, topo_contour_cb, nullptr, ctx);
        ctx->current_surf = nullptr;
        ctx->current_surf_id = -1;
        ctx->current_surf_feat_id = -1;
        ctx->current_surf_has_normal = false;
    }

    ctx->entry->surfaces.push_back(std::move(ts));
    ctx->entry->surface_boxes.push_back(ctx->entry->surfaces.back().bbox);
    return PRO_TK_NO_ERROR;
}

} // namespace

// ============================================================================
// ModelTopologyEntry BVH ray occlusion helper (for inner/outer role)
// ============================================================================
bool ModelTopologyEntry::ray_hits_any_other_surface(const double orig[3], const double dir[3],
                                                    int ignore_surf_id, double max_t,
                                                    double min_self_t) const {
    if (tri_bvh.empty())
        return false;
    double inv_dir[3] = {
        std::fabs(dir[0]) > 1e-12 ? 1.0 / dir[0] : 1e12,
        std::fabs(dir[1]) > 1e-12 ? 1.0 / dir[1] : 1e12,
        std::fabs(dir[2]) > 1e-12 ? 1.0 / dir[2] : 1e12,
    };
    int stack[64];
    int sp = 0;
    stack[sp++] = 0;
    while (sp > 0) {
        int ni = stack[--sp];
        const BvhNode &nd = tri_bvh.nodes[static_cast<size_t>(ni)];
        if (!ray_aabb_intersect(orig, inv_dir, nd.box, max_t))
            continue;
        if (nd.count > 0) {
            for (int i = 0; i < nd.count; ++i) {
                const TopoTri &tri = triangles[static_cast<size_t>(
                    tri_bvh.item_indices[static_cast<size_t>(nd.start + i)])];
                double hit_t = 0.0;
                if (ray_triangle_hit_t(orig, dir, tri, max_t, hit_t)) {
                    if (tri.surface_id == ignore_surf_id && hit_t < min_self_t)
                        continue;
                    return true;
                }
            }
        } else {
            if (nd.left >= 0 && sp < 63) stack[sp++] = nd.left;
            if (nd.right >= 0 && sp < 63) stack[sp++] = nd.right;
        }
    }
    return false;
}

double ModelTopologyEntry::point_to_surface_dist(int surf_id, const double p[3],
                                                 const TopoSurface *sf_opt) const {
    auto it = surf_tri_indices.find(surf_id);
    if (it != surf_tri_indices.end() && !it->second.empty()) {
        double best_d2 = 1e30;
        for (int idx : it->second) {
            if (idx < 0 || static_cast<size_t>(idx) >= triangles.size())
                continue;
            const TopoTri &tri = triangles[static_cast<size_t>(idx)];
            double d2 = point_triangle_dist_sq(p, tri.v0, tri.v1, tri.v2);
            if (d2 < best_d2)
                best_d2 = d2;
        }
        if (best_d2 < 1e29)
            return std::sqrt(best_d2);
    }

    const TopoSurface *sf = sf_opt;
    if (!sf) {
        for (const auto &s : surfaces) {
            if (s.id == surf_id) {
                sf = &s;
                break;
            }
        }
    }
    if (!sf)
        return 1e15;

    double aabb_d2 = sf->bbox.dist_sq_to_point(p[0], p[1], p[2]);
    if (sf->has_normal) {
        double nlen = std::sqrt(sf->normal[0] * sf->normal[0] + sf->normal[1] * sf->normal[1] +
                                sf->normal[2] * sf->normal[2]);
        if (nlen > 1e-9) {
            double plane_d = std::fabs((p[0] - sf->origin[0]) * sf->normal[0] +
                                       (p[1] - sf->origin[1]) * sf->normal[1] +
                                       (p[2] - sf->origin[2]) * sf->normal[2]) /
                             nlen;
            return std::sqrt(std::max(aabb_d2, plane_d * plane_d));
        }
    }
    return std::sqrt(aabb_d2);
}

// Ultra-fast 2-RPC model signature (~2 ms) for L3 topology cache validation
uint64_t compute_fast_model_sig(ProMdl mdl) {
    if (!mdl)
        return 0;
    uint64_t h = 14695981039346656037ULL;
    const ProSolid solid = static_cast<ProSolid>(mdl);
    int *fids = nullptr;
    ProFeatStatus *fsts = nullptr;
    int nf = 0;
    ProArrayAlloc(0, sizeof(int), 1, reinterpret_cast<ProArray *>(&fids));
    ProArrayAlloc(0, sizeof(ProFeatStatus), 1, reinterpret_cast<ProArray *>(&fsts));
    if (ProSolidFeatstatusGet(solid, &fids, &fsts, &nf) == PRO_TK_NO_ERROR && fids && fsts) {
        h = fnv1a_update(h, &nf, sizeof(nf));
        h = fnv1a_update(h, fids, static_cast<size_t>(nf) * sizeof(int));
        h = fnv1a_update(h, fsts, static_cast<size_t>(nf) * sizeof(ProFeatStatus));
    }
    if (fids) ProArrayFree(reinterpret_cast<ProArray *>(&fids));
    if (fsts) ProArrayFree(reinterpret_cast<ProArray *>(&fsts));

    Pro3dPnt box[2] = {};
    if (ProSolidOutlineGet(solid, box) == PRO_TK_NO_ERROR) {
        int64_t qb[6] = {
            static_cast<int64_t>(std::llround(box[0][0] * 1e4)),
            static_cast<int64_t>(std::llround(box[0][1] * 1e4)),
            static_cast<int64_t>(std::llround(box[0][2] * 1e4)),
            static_cast<int64_t>(std::llround(box[1][0] * 1e4)),
            static_cast<int64_t>(std::llround(box[1][1] * 1e4)),
            static_cast<int64_t>(std::llround(box[1][2] * 1e4)),
        };
        h = fnv1a_update(h, qb, sizeof(qb));
    }
    return h == 0 ? 1ULL : h;
}

// ============================================================================
// Fast L1 summary & fingerprint (0 KB disk write, target 15~40 ms warm)
// Uses 1-shot ProSolidFeatstatusGet + per-model feat_type_cache to avoid
// 3*N cross-process RPC storms on 1000+ feature models.
// ============================================================================
bool compute_solid_geom_outline(ProMdl mdl, Pro3dPnt out_box[2]) {
    if (!mdl)
        return false;
    ProMdlType mt = PRO_MDL_UNUSED;
    if (ProMdlTypeGet(mdl, &mt) != PRO_TK_NO_ERROR)
        return false;
    if (mt != PRO_MDL_PART && mt != PRO_MDL_ASSEMBLY)
        return false;
    ProSolid solid = static_cast<ProSolid>(mdl);

    // 1. For solid parts: union active ProSolidBody outlines ONLY (strictly excludes leftover
    // sketches, curves, datums, CSYS, and removed/mirrored-away construction bodies!).
    if (mt == PRO_MDL_PART) {
        ProSolidBody *bodies = nullptr;
        if (ProSolidBodiesCollect(solid, &bodies) == PRO_TK_NO_ERROR && bodies) {
            int nb = 0;
            ProArraySizeGet(reinterpret_cast<ProArray>(bodies), &nb);
            Aabb3 ub;
            for (int i = 0; i < nb; ++i) {
                ProSolidBodyState st = PRO_BODY_STATE_NONE;
                if (ProSolidBodyStateGet(&bodies[i], &st) == PRO_TK_NO_ERROR &&
                    st == PRO_BODY_STATE_ACTIVE) {
                    ProOutline bb = {};
                    if (ProSolidBodyOutlineGet(&bodies[i], bb) == PRO_TK_NO_ERROR) {
                        ub.expand(bb[0][0], bb[0][1], bb[0][2]);
                        ub.expand(bb[1][0], bb[1][1], bb[1][2]);
                    }
                }
            }
            ProArrayFree(reinterpret_cast<ProArray *>(&bodies));
            if (ub.valid()) {
                for (int k = 0; k < 3; ++k) {
                    out_box[0][k] = ub.lo[k];
                    out_box[1][k] = ub.hi[k];
                }
                return true;
            }
        }
    }

    // 2. For assemblies or surface-only parts: ProSolidOutlineCompute excluding non-solid datums & curves.
    ProMatrix ident = {{1, 0, 0, 0}, {0, 1, 0, 0}, {0, 0, 1, 0}, {0, 0, 0, 1}};
    ProSolidOutlExclTypes excl[] = {
        PRO_OUTL_EXC_DATUM_PLANE, PRO_OUTL_EXC_DATUM_POINT, PRO_OUTL_EXC_DATUM_CSYS,
        PRO_OUTL_EXC_DATUM_AXES,  PRO_OUTL_EXC_ALL_CRVS,
    };
    if (ProSolidOutlineCompute(solid, ident, excl, 5, out_box) == PRO_TK_NO_ERROR)
        return true;

    return ProSolidOutlineGet(solid, out_box) == PRO_TK_NO_ERROR;
}

FastSummaryResult compute_fast_summary(ProMdl mdl, DaemonSessionState *session, bool full_types,
                                       bool include_ext_refs) {
    FastSummaryResult res;
    if (!mdl)
        return res;
    const auto t_start = std::chrono::steady_clock::now();

    ProMdlName mn = {};
    if (ProMdlMdlnameGet(mdl, mn) == PRO_TK_NO_ERROR)
        res.model_name = utf8(mn);
    ProMdlType mt = PRO_MDL_PART;
    ProMdlTypeGet(mdl, &mt);
    res.model_type = mdl_type_str(mt);
    ProPath orig = {};
    if (include_ext_refs && ProMdlOriginGet(mdl, orig) == PRO_TK_NO_ERROR)
        res.origin_path = utf8(orig);

    // 1. Units (1-2 calls; cached per model for fast reuse)
    ProUnitsystem us = {};
    if (ProMdlPrincipalunitsystemGet(mdl, &us) == PRO_TK_NO_ERROR) {
        if (us.name[0])
            res.units_system = utf8(us.name);
        ProUnititem lu = {};
        if (ProUnitsystemUnitGet(&us, PRO_UNITTYPE_LENGTH, &lu) == PRO_TK_NO_ERROR) {
            res.units_length = utf8(lu.name);
            res.mm_scale = unit_scale_to_mm(lu.name);
            if (session)
                session->mm_scale_cache[mdl] = res.mm_scale;
        }
    }

    const double s = res.mm_scale;
    const ProSolid solid = static_cast<ProSolid>(mdl);

    if (mt == PRO_MDL_PART || mt == PRO_MDL_ASSEMBLY) {
        // 2. Mass properties (1 call; fallback density=1.0 if missing material)
        const auto t_mass0 = std::chrono::steady_clock::now();
        ProMassProperty mp = {};
        ProError mperr = ProSolidMassPropertyWithDensityGet(solid, nullptr,
                                                            PRO_MP_DENS_USE_IF_MISSING, 1.0, &mp);
        if (mperr != PRO_TK_NO_ERROR)
            mperr = ProSolidMassPropertyGet(solid, nullptr, &mp);
        if (mperr == PRO_TK_NO_ERROR) {
            if (std::isfinite(mp.volume) && mp.volume > 0.0) {
                res.volume_mm3 = mp.volume * s * s * s;
                res.solid = true;
            }
            if (std::isfinite(mp.surface_area) && mp.surface_area > 0.0)
                res.area_mm2 = mp.surface_area * s * s;
            if (std::isfinite(mp.mass) && mp.mass > 0.0) {
                res.mass_known = true;
                res.mass_g = mp.mass;
            }
        }
        res.prof_mass_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                               std::chrono::steady_clock::now() - t_mass0)
                               .count();

        const auto t_meta0 = std::chrono::steady_clock::now();
        // 3 & 4. Bodies + active solid geometry bounding box (excludes leftover sketches/datums/curves!)
        bool got_bbox = false;
        Pro3dPnt box[2] = {};
        if (mt == PRO_MDL_PART) {
            ProSolidBody *bodies = nullptr;
            if (ProSolidBodiesCollect(solid, &bodies) == PRO_TK_NO_ERROR && bodies) {
                int nb = 0;
                ProArraySizeGet(reinterpret_cast<ProArray>(bodies), &nb);
                res.bodies_total = nb;
                Aabb3 ub;
                for (int i = 0; i < nb; ++i) {
                    ProSolidBodyState st = PRO_BODY_STATE_NONE;
                    if (ProSolidBodyStateGet(&bodies[i], &st) == PRO_TK_NO_ERROR &&
                        st == PRO_BODY_STATE_ACTIVE) {
                        res.active_bodies++;
                        ProOutline bb = {};
                        if (ProSolidBodyOutlineGet(&bodies[i], bb) == PRO_TK_NO_ERROR) {
                            ub.expand(bb[0][0], bb[0][1], bb[0][2]);
                            ub.expand(bb[1][0], bb[1][1], bb[1][2]);
                        }
                    }
                }
                ProArrayFree(reinterpret_cast<ProArray *>(&bodies));
                if (ub.valid()) {
                    for (int i = 0; i < 3; ++i) {
                        box[0][i] = ub.lo[i];
                        box[1][i] = ub.hi[i];
                    }
                    got_bbox = true;
                }
            }
            if (res.active_bodies > 0)
                res.solid = true;
        }
        if (!got_bbox) {
            ProMatrix ident = {{1, 0, 0, 0}, {0, 1, 0, 0}, {0, 0, 1, 0}, {0, 0, 0, 1}};
            ProSolidOutlExclTypes excl[] = {
                PRO_OUTL_EXC_DATUM_PLANE, PRO_OUTL_EXC_DATUM_POINT, PRO_OUTL_EXC_DATUM_CSYS,
                PRO_OUTL_EXC_DATUM_AXES,  PRO_OUTL_EXC_ALL_CRVS,
            };
            if (ProSolidOutlineCompute(solid, ident, excl, 5, box) == PRO_TK_NO_ERROR ||
                ProSolidOutlineGet(solid, box) == PRO_TK_NO_ERROR) {
                got_bbox = true;
            }
        }
        if (got_bbox) {
            for (int i = 0; i < 3; ++i) {
                res.bbox_min[i] = box[0][i] * s;
                res.bbox_max[i] = box[1][i] * s;
                res.bbox_mm[i] = std::max(0.0, (box[1][i] - box[0][i]) * s);
            }
        }

        // 5. Solid accuracy (1 call; skipped only on internal pre-save light check)
        if (include_ext_refs) {
            ProAccuracyType acc_type = PRO_ACCURACY_RELATIVE;
            double acc_val = 0.0;
            if (ProSolidAccuracyGet(solid, &acc_type, &acc_val) == PRO_TK_NO_ERROR) {
                if (acc_type == PRO_ACCURACY_ABSOLUTE) {
                    res.accuracy_type = "absolute";
                    res.accuracy_mm = acc_val * s;
                } else {
                    res.accuracy_type = "relative";
                    double max_dim =
                        std::max({res.bbox_mm[0], res.bbox_mm[1], res.bbox_mm[2], 1.0});
                    res.accuracy_mm = acc_val * max_dim;
                }
            }
        }

        // 6. External dependencies count (1 call)
        if (include_ext_refs && mt == PRO_MDL_PART) {
            ProMdlnameShortdata *deps = nullptr;
            ProMdlfileType *dep_types = nullptr;
            int dep_count = 0;
            if (ProMdlDependenciesDataList(mdl, &deps, &dep_types, &dep_count) == PRO_TK_NO_ERROR) {
                res.external_refs_count = dep_count;
                if (deps) ProArrayFree(reinterpret_cast<ProArray *>(&deps));
                if (dep_types) ProArrayFree(reinterpret_cast<ProArray *>(&dep_types));
            }
        }
        res.prof_meta_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                               std::chrono::steady_clock::now() - t_meta0)
                               .count();

        // 7. Batch feature status (1 single RPC!) + cached feature type lookup
        const auto t_feats0 = std::chrono::steady_clock::now();
        int *feat_ids = nullptr;
        ProFeatStatus *feat_statuses = nullptr;
        int num_feats = 0;
        ProArrayAlloc(0, sizeof(int), 1, reinterpret_cast<ProArray *>(&feat_ids));
        ProArrayAlloc(0, sizeof(ProFeatStatus), 1, reinterpret_cast<ProArray *>(&feat_statuses));
        ProError fserr = ProSolidFeatstatusGet(solid, &feat_ids, &feat_statuses, &num_feats);
        if (fserr == PRO_TK_NO_ERROR && feat_ids && feat_statuses) {
            auto *ft_map = session ? &session->feat_type_cache[mdl] : nullptr;
            uint64_t digest = 14695981039346656037ULL;
            uint64_t status_digest = 14695981039346656037ULL;
            res.features_total = num_feats;
            for (int i = 0; i < num_feats; ++i) {
                const int fid = feat_ids[i];
                const ProFeatStatus fs = feat_statuses[i];
                if (fs == PRO_FEAT_ACTIVE) {
                    res.features_active++;
                } else if (fs == PRO_FEAT_SUPPRESSED || fs == PRO_FEAT_FAMTAB_SUPPRESSED ||
                           fs == PRO_FEAT_SIMP_REP_SUPPRESSED || fs == PRO_FEAT_PROG_SUPPRESSED) {
                    res.features_suppressed++;
                } else if (fs == PRO_FEAT_UNREGENERATED) {
                    res.features_failed++;
                }

                // Only query ProFeatureIsIncomplete on suspicious non-active/non-suppressed features
                if (fs != PRO_FEAT_ACTIVE && fs != PRO_FEAT_SUPPRESSED &&
                    fs != PRO_FEAT_FAMTAB_SUPPRESSED && fs != PRO_FEAT_SIMP_REP_SUPPRESSED &&
                    fs != PRO_FEAT_PROG_SUPPRESSED) {
                    ProFeature fh = {};
                    fh.id = fid;
                    fh.type = PRO_FEATURE;
                    fh.owner = mdl;
                    ProBoolean inc = PRO_B_FALSE;
                    if (ProFeatureIsIncomplete(&fh, &inc) == PRO_TK_NO_ERROR && inc == PRO_B_TRUE)
                        res.features_incomplete++;
                }

                int pair[2] = {fid, static_cast<int>(fs)};
                status_digest = fnv1a_update(status_digest, pair, sizeof(pair));

                int ftype_int = 0;
                if (full_types) {
                    ftype_int = -1;
                    if (ft_map) {
                        auto it = ft_map->find(fid);
                        if (it != ft_map->end())
                            ftype_int = it->second;
                    }
                    if (ftype_int < 0) {
                        ProFeature fh = {};
                        fh.id = fid;
                        fh.type = PRO_FEATURE;
                        fh.owner = mdl;
                        ProFeattype ft = PRO_FEAT_FIRST_FEAT;
                        if (ProFeatureTypeGet(&fh, &ft) == PRO_TK_NO_ERROR) {
                            ftype_int = static_cast<int>(ft);
                            if (ft_map)
                                (*ft_map)[fid] = ftype_int;
                        } else {
                            ftype_int = 0;
                        }
                    }

                    const char *known_cstr = feat_type_name_cstr(ftype_int);
                    std::string tname =
                        known_cstr ? std::string(known_cstr) : feat_type_name(ftype_int);
                    if (tname == "other")
                        res.other_feature_count++;
                    res.feature_type_counts[tname]++;
                }

                int triple[3] = {fid, ftype_int, static_cast<int>(fs)};
                digest = fnv1a_update(digest, triple, sizeof(triple));
            }
            res.feature_digest = hex64(digest);
            res.feature_status_digest = hex64(status_digest);
        } else {
            // Fallback to visit if ProSolidFeatstatusGet is unsupported on this model
            L1FeatAccum acc;
            acc.res = &res;
            ProSolidFeatVisit(solid, l1_feat_visit_cb, nullptr, &acc);
            res.feature_digest = hex64(acc.digest);
            res.feature_status_digest = res.feature_digest;
        }
        if (feat_ids)
            ProArrayFree(reinterpret_cast<ProArray *>(&feat_ids));
        if (feat_statuses)
            ProArrayFree(reinterpret_cast<ProArray *>(&feat_statuses));
        res.prof_feats_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                                std::chrono::steady_clock::now() - t_feats0)
                                .count();
    }
    (void)t_start;

    // 8. Deterministic state_hash (100% decoupled from ProMdlModificationVerify!)
    uint64_t sh = 14695981039346656037ULL;
    sh = fnv1a_str(sh, res.units_system);
    sh = fnv1a_str(sh, res.feature_digest);
    int64_t qvals[6] = {
        res.active_bodies,
        static_cast<int64_t>(std::llround(res.volume_mm3 * 1e4)),
        static_cast<int64_t>(std::llround(res.area_mm2 * 1e4)),
        static_cast<int64_t>(std::llround(res.bbox_mm[0] * 1e4)),
        static_cast<int64_t>(std::llround(res.bbox_mm[1] * 1e4)),
        static_cast<int64_t>(std::llround(res.bbox_mm[2] * 1e4)),
    };
    sh = fnv1a_update(sh, qvals, sizeof(qvals));
    res.state_hash = hex64(sh);
    return res;
}

// ============================================================================
// L3 ModelTopologyCache builder (single ProPartTessellate + flat AABB/BVH)
// ============================================================================
std::shared_ptr<ModelTopologyEntry> get_or_build_topology(DaemonSessionState &session, ProMdl mdl,
                                                          const std::string &state_hash,
                                                          bool &out_cache_hit,
                                                          bool need_tessellation,
                                                          bool need_edges,
                                                          uint64_t fast_sig,
                                                          const FastSummaryResult *summary_opt,
                                                          bool need_area) {
    const bool want_area = need_area || need_tessellation;
    if (auto cached = session.find_topo_cache(mdl, state_hash)) {
        if ((!need_tessellation || cached->has_tessellation) &&
            (!need_edges || cached->has_edges) && (!want_area || cached->has_surface_area)) {
            if (fast_sig != 0 && cached->fast_sig == 0)
                cached->fast_sig = fast_sig;
            if (summary_opt && !cached->cached_summary)
                cached->cached_summary = std::make_shared<FastSummaryResult>(*summary_opt);
            out_cache_hit = true;
            return cached;
        }
    }
    out_cache_hit = false;
    const auto t0 = std::chrono::steady_clock::now();

    auto entry = std::make_shared<ModelTopologyEntry>();
    entry->mdl = mdl;
    entry->state_hash = state_hash;
    entry->fast_sig = fast_sig;
    entry->has_tessellation = need_tessellation;
    entry->has_edges = need_edges;
    entry->has_surface_area = want_area;
    if (summary_opt)
        entry->cached_summary = std::make_shared<FastSummaryResult>(*summary_opt);

    double s = 1.0;
    auto sit = session.mm_scale_cache.find(mdl);
    if (sit != session.mm_scale_cache.end() && sit->second > 0.0) {
        s = sit->second;
    } else {
        InspectionLengthUnits lu = inspect_length_units(mdl);
        s = unit_scale_to_mm(lu.length.name);
        session.mm_scale_cache[mdl] = s;
    }

    Pro3dPnt box[2] = {};
    if (ProSolidOutlineGet(static_cast<ProSolid>(mdl), box) == PRO_TK_NO_ERROR) {
        entry->global_bbox.expand(box[0][0] * s, box[0][1] * s, box[0][2] * s);
        entry->global_bbox.expand(box[1][0] * s, box[1][1] * s, box[1][2] * s);
    }

    // 1. Single ProPartTessellate for closed triangle mesh + BVH + per-surface on-surface sample
    struct SurfSample {
        double max_area2 = -1.0;
        double pt[3] = {0, 0, 0};
        double normal[3] = {0, 0, 1};
    };
    std::unordered_map<int, SurfSample> surf_samples;

    ProMdlType mt = PRO_MDL_PART;
    ProMdlTypeGet(mdl, &mt);
    if (need_tessellation && mt == PRO_MDL_PART) {
        ProSurfaceTessellationData *tess = nullptr;
        ProError terr =
            ProPartTessellate(static_cast<ProPart>(mdl), 0.02 / s, 0.5, PRO_B_FALSE, &tess);
        if (terr == PRO_TK_NO_ERROR && tess) {
            int nsurf = 0;
            ProArraySizeGet(reinterpret_cast<ProArray>(tess), &nsurf);
            for (int i = 0; i < nsurf; ++i) {
                int sid = -1;
                if (tess[i].surface)
                    ProSurfaceIdGet(tess[i].surface, &sid);
                const int nf = tess[i].n_facets;
                const int nv = tess[i].n_vertices;
                for (int f = 0; f < nf; ++f) {
                    int i0 = tess[i].facets[f][0];
                    int i1 = tess[i].facets[f][1];
                    int i2 = tess[i].facets[f][2];
                    if (i0 < 0 || i0 >= nv || i1 < 0 || i1 >= nv || i2 < 0 || i2 >= nv)
                        continue;
                    TopoTri tri;
                    tri.surface_id = sid;
                    Aabb3 tb;
                    for (int k = 0; k < 3; ++k) {
                        tri.v0[k] = tess[i].vertices[i0][k] * s;
                        tri.v1[k] = tess[i].vertices[i1][k] * s;
                        tri.v2[k] = tess[i].vertices[i2][k] * s;
                    }
                    tb.expand(tri.v0[0], tri.v0[1], tri.v0[2]);
                    tb.expand(tri.v1[0], tri.v1[1], tri.v1[2]);
                    tb.expand(tri.v2[0], tri.v2[1], tri.v2[2]);

                    // Track largest triangle centroid & outward normal per surface for BVH hemisphere rays
                    double e1[3] = {tri.v1[0] - tri.v0[0], tri.v1[1] - tri.v0[1],
                                    tri.v1[2] - tri.v0[2]};
                    double e2[3] = {tri.v2[0] - tri.v0[0], tri.v2[1] - tri.v0[1],
                                    tri.v2[2] - tri.v0[2]};
                    double cr[3] = {e1[1] * e2[2] - e1[2] * e2[1], e1[2] * e2[0] - e1[0] * e2[2],
                                    e1[0] * e2[1] - e1[1] * e2[0]};
                    double area2 = cr[0] * cr[0] + cr[1] * cr[1] + cr[2] * cr[2];
                    auto &smp = surf_samples[sid];
                    if (area2 > smp.max_area2) {
                        smp.max_area2 = area2;
                        for (int k = 0; k < 3; ++k)
                            smp.pt[k] = (tri.v0[k] + tri.v1[k] + tri.v2[k]) / 3.0;
                        double nx = cr[0], ny = cr[1], nz = cr[2];
                        if (tess[i].normals) {
                            double anx = (tess[i].normals[i0][0] + tess[i].normals[i1][0] +
                                          tess[i].normals[i2][0]);
                            double any = (tess[i].normals[i0][1] + tess[i].normals[i1][1] +
                                          tess[i].normals[i2][1]);
                            double anz = (tess[i].normals[i0][2] + tess[i].normals[i1][2] +
                                          tess[i].normals[i2][2]);
                            if (anx * anx + any * any + anz * anz > 1e-12) {
                                nx = anx;
                                ny = any;
                                nz = anz;
                            }
                        }
                        double nl = std::sqrt(nx * nx + ny * ny + nz * nz);
                        if (nl > 1e-12) {
                            smp.normal[0] = nx / nl;
                            smp.normal[1] = ny / nl;
                            smp.normal[2] = nz / nl;
                        }
                    }

                    int tri_idx = static_cast<int>(entry->triangles.size());
                    entry->triangles.push_back(tri);
                    entry->tri_boxes.push_back(tb);
                    if (sid >= 0)
                        entry->surf_tri_indices[sid].push_back(tri_idx);
                }
            }
            ProPartTessellationFree(&tess);
        }
        entry->tri_bvh.build(entry->tri_boxes);
    }

    // 2. Per-surface analytic metadata + edges (zero edge_near_polylines!)
    TopoBuildCtx bctx;
    bctx.mdl = mdl;
    bctx.scale = s;
    bctx.collect_edges = need_edges;
    bctx.compute_surface_area = want_area;
    bctx.compute_feat_names = need_tessellation;
    bctx.entry = entry.get();
    ProSolidSurfaceVisit(static_cast<ProSolid>(mdl), topo_surface_cb, nullptr, &bctx);

    // 3. Deterministic surface role assignment (top|bottom|side|inner|outer):
    // Dual-proof for inner|outer:
    //   Proof 1: ProGeomitemFeatureGet belongs to PRO_FEAT_SHELL -> direct inner.
    //   Proof 2: BVH external hemisphere 6-ray occlusion (>65%, i.e. >=4/6 hits -> inner; else outer).
    const double tol_z = 0.05;
    constexpr double kCos45 = 0.7071067811865475;
    constexpr double kSin45 = 0.7071067811865475;
    for (auto &sf : entry->surfaces) {
        if (sf.feature_type == "shell") {
            sf.is_inner = true;
            sf.occlusion_ratio = 1.0;
            sf.role = "inner";
            continue;
        }
        // Compute external hemisphere 6-ray occlusion on BVH when available
        bool bvh_inner = false;
        if (!entry->tri_bvh.empty()) {
            double c[3] = {sf.bbox.center(0), sf.bbox.center(1), sf.bbox.center(2)};
            double n[3] = {0, 0, 1};
            bool have_n = false;
            auto it_s = surf_samples.find(sf.id);
            if (it_s != surf_samples.end() && it_s->second.max_area2 >= 0.0) {
                memcpy(c, it_s->second.pt, sizeof(c));
                memcpy(n, it_s->second.normal, sizeof(n));
                have_n = true;
                // Align sampled normal with exact analytic outward normal when planar
                if (sf.has_normal) {
                    double d = n[0] * sf.normal[0] + n[1] * sf.normal[1] + n[2] * sf.normal[2];
                    if (d < 0.0) {
                        n[0] = -n[0];
                        n[1] = -n[1];
                        n[2] = -n[2];
                    }
                }
            } else if (sf.has_normal) {
                memcpy(n, sf.normal, sizeof(n));
                have_n = true;
            }
            if (have_n) {
                double orig[3] = {c[0] + n[0] * 0.02, c[1] + n[1] * 0.02, c[2] + n[2] * 0.02};
                // Build orthonormal tangent basis (u, v) perpendicular to outward normal n
                double arb[3] = {std::fabs(n[0]) < 0.9 ? 1.0 : 0.0,
                                 std::fabs(n[0]) < 0.9 ? 0.0 : 1.0, 0.0};
                double u[3] = {n[1] * arb[2] - n[2] * arb[1], n[2] * arb[0] - n[0] * arb[2],
                               n[0] * arb[1] - n[1] * arb[0]};
                double ul = std::sqrt(u[0] * u[0] + u[1] * u[1] + u[2] * u[2]);
                if (ul > 1e-12) {
                    u[0] /= ul;
                    u[1] /= ul;
                    u[2] /= ul;
                }
                double v[3] = {n[1] * u[2] - n[2] * u[1], n[2] * u[0] - n[0] * u[2],
                               n[0] * u[1] - n[1] * u[0]};
                double rays[6][3];
                memcpy(rays[0], n, sizeof(rays[0]));
                for (int r = 0; r < 5; ++r) {
                    double ang = (2.0 * kPi * static_cast<double>(r)) / 5.0;
                    double ca = std::cos(ang), sa = std::sin(ang);
                    for (int k = 0; k < 3; ++k)
                        rays[r + 1][k] = kCos45 * n[k] + kSin45 * (ca * u[k] + sa * v[k]);
                }
                int hits = 0;
                for (int r = 0; r < 6; ++r) {
                    if (entry->ray_hits_any_other_surface(orig, rays[r], sf.id))
                        hits++;
                }
                sf.occlusion_ratio = static_cast<double>(hits) / 6.0;
                if (hits >= 4) { // >= 66.7% (> 65%) occluded -> inner cavity surface
                    bvh_inner = true;
                }
            }
        }
        if (bvh_inner) {
            sf.is_inner = true;
            sf.role = "inner";
            continue;
        }
        sf.is_inner = false;
        if (sf.has_normal && entry->global_bbox.valid()) {
            if (sf.normal[2] > 0.95 && std::fabs(sf.bbox.hi[2] - entry->global_bbox.hi[2]) <= tol_z) {
                sf.role = "top";
                continue;
            }
            if (sf.normal[2] < -0.95 && std::fabs(sf.bbox.lo[2] - entry->global_bbox.lo[2]) <= tol_z) {
                sf.role = "bottom";
                continue;
            }
        }
        sf.role = (sf.has_normal && std::fabs(sf.normal[2]) < 0.25) ? "side" : "outer";
    }

    entry->surface_bvh.build(entry->surface_boxes);
    entry->edge_bvh.build(entry->edge_boxes);
    entry->build_ms = static_cast<int>(std::chrono::duration_cast<std::chrono::milliseconds>(
                                           std::chrono::steady_clock::now() - t0)
                                           .count());

    session.put_topo_cache(entry);
    return entry;
}

// ============================================================================
// Command handlers
// ============================================================================
J handle_v2_ping(JobContext &ctx, const J &) {
    ProConnectionId cid = {};
    if (ProEngineerConnectIdGet(cid) != PRO_TK_NO_ERROR) {
        ctx.session.watchdog.creo_alive = false;
        ctx.session.running = false;
        return ctx.err("DAEMON_UNAVAILABLE", "Creo Toolkit session disconnected.", "ping");
    }
    int win_id = -1;
    bool gui_avail = (ProWindowCurrentGet(&win_id) == PRO_TK_NO_ERROR && win_id >= 0);
    ctx.session.watchdog.gui_available = gui_avail;
    return ctx.ok({
        {"pid", GetCurrentProcessId()},
        {"connect_id", std::string(cid)},
        {"session_fingerprint", ctx.session.watchdog.session_fingerprint},
        {"creo_release_numeric", ctx.session.watchdog.creo_release_numeric},
        {"gui_available", gui_avail},
        {"daemon_loaded_count", ctx.session.loaded_lru.size()},
        {"topo_cache_count", ctx.session.topo_cache.size()},
        {"protocol_version", 2},
    });
}

J handle_v2_session(JobContext &ctx, const J &req) {
    const std::string action = req.value("action", "status");
    ctx.set_stage("session_" + action);

    if (action == "shutdown") {
        ctx.session.running = false;
        return ctx.ok({{"stopping", true}});
    }

    if (action == "status" || action == "list") {
        ProMdl cur = nullptr;
        ProMdlCurrentGet(&cur);
        J active_obj = nullptr;
        J models = J::array();
        const ProMdlType types[3] = {PRO_MDL_PART, PRO_MDL_ASSEMBLY, PRO_MDL_DRAWING};
        for (ProMdlType mt : types) {
            ProMdl *arr = nullptr;
            int cnt = 0;
            if (ProSessionMdlList(mt, &arr, &cnt) == PRO_TK_NO_ERROR && arr) {
                for (int i = 0; i < cnt; ++i) {
                    ProMdlName mn = {};
                    ProMdlMdlnameGet(arr[i], mn);
                    ProPath orig = {};
                    ProMdlOriginGet(arr[i], orig);
                    ProBoolean mod = PRO_B_FALSE;
                    ProMdlModificationVerify(arr[i], &mod);
                    J entry = {
                        {"name", utf8(mn)},
                        {"type", mdl_type_str(mt)},
                        {"path", utf8(orig)},
                        {"modified", mod == PRO_B_TRUE},
                        {"is_active", arr[i] == cur},
                        {"loaded_by_daemon", ctx.session.is_daemon_loaded(arr[i])},
                    };
                    if (arr[i] == cur)
                        active_obj = entry;
                    models.push_back(std::move(entry));
                }
                ProArrayFree(reinterpret_cast<ProArray *>(&arr));
            }
        }
        ProPath cwd = {};
        ProDirectoryCurrentGet(cwd);
        int win_id = -1;
        bool gui_avail = (ProWindowCurrentGet(&win_id) == PRO_TK_NO_ERROR && win_id >= 0);
        if (action == "list") {
            return ctx.ok({{"models", std::move(models)}, {"active_model", active_obj}});
        }
        return ctx.ok({
            {"connect_id", ctx.session.watchdog.connect_id},
            {"session_fingerprint", ctx.session.watchdog.session_fingerprint},
            {"creo_release_numeric", ctx.session.watchdog.creo_release_numeric},
            {"gui_available", gui_avail},
            {"active_model", active_obj.is_object() ? active_obj["name"] : J(nullptr)},
            {"active_model_info", active_obj},
            {"work_dir", utf8(cwd)},
            {"loaded_models_count", models.size()},
            {"daemon_lru_count", ctx.session.loaded_lru.size()},
            {"open_models", [&]() {
                 J names = J::array();
                 for (const auto &m : models)
                     names.push_back(m["name"]);
                 return names;
             }()},
        });
    }

    if (action == "exists") {
        std::string target = req.value("target", "");
        if (target.empty())
            return ctx.err("VALIDATION_ERROR", "target is required for session action=exists");
        std::wstring rp, mname;
        ProMdlType mt = PRO_MDL_PART;
        DaemonSessionState::parse_target_spec(target, rp, mname, mt);
        ProMdlName mn = {};
        wcscpy_s(mn, PRO_MDLNAME_SIZE, mname.c_str());
        ProMdl existing = nullptr;
        ProMdlfileType ft = (mt == PRO_MDL_ASSEMBLY)  ? PRO_MDLFILE_ASSEMBLY
                            : (mt == PRO_MDL_DRAWING) ? PRO_MDLFILE_DRAWING
                                                      : PRO_MDLFILE_PART;
        bool exists = (ProMdlnameInit(mn, ft, &existing) == PRO_TK_NO_ERROR && existing != nullptr);
        return ctx.ok({{"exists", exists}, {"name", utf8(mname)}, {"type", mdl_type_str(mt)}});
    }

    if (action == "open") {
        std::string target = req.value("target", "");
        if (target.empty())
            return ctx.err("VALIDATION_ERROR", "target is required for session action=open");
        ProMdl mdl = nullptr;
        bool loaded_by_daemon = false;
        std::string errmsg;
        ProError err = ctx.session.resolve_or_load_model(target, mdl, loaded_by_daemon, errmsg);
        if (err != PRO_TK_NO_ERROR || !mdl)
            return ctx.err("VALIDATION_ERROR", errmsg, "session_open", static_cast<int>(err));
        FastSummaryResult fs = compute_fast_summary(mdl, &ctx.session);
        return ctx.ok({{"model",
                        {{"name", fs.model_name},
                         {"type", fs.model_type},
                         {"path", fs.origin_path},
                         {"state_hash", fs.state_hash}}},
                       {"loaded_by_daemon", loaded_by_daemon}});
    }

    if (action == "close" || action == "erase") {
        std::string target = req.value("target", "");
        bool force = req.value("force_erase", false);
        if (target.empty())
            return ctx.err("VALIDATION_ERROR", "target is required for session action=" + action);
        std::wstring rp, mname;
        ProMdlType mt = PRO_MDL_PART;
        DaemonSessionState::parse_target_spec(target, rp, mname, mt);
        ProMdlName mn = {};
        wcscpy_s(mn, PRO_MDLNAME_SIZE, mname.c_str());
        ProMdl mdl = nullptr;
        ProMdlfileType ft = (mt == PRO_MDL_ASSEMBLY)  ? PRO_MDLFILE_ASSEMBLY
                            : (mt == PRO_MDL_DRAWING) ? PRO_MDLFILE_DRAWING
                                                      : PRO_MDLFILE_PART;
        if (ProMdlnameInit(mn, ft, &mdl) != PRO_TK_NO_ERROR || !mdl)
            return ctx.ok({{"erased", false}, {"name", utf8(mname)}, {"reason", "not_in_session"}});

        ProBoolean mod = PRO_B_FALSE;
        ProMdlModificationVerify(mdl, &mod);
        if (mod == PRO_B_TRUE && !force) {
            return ctx.ok({{"erased", false},
                           {"name", utf8(mname)},
                           {"skipped_modified", true},
                           {"reason", "model_has_unsaved_modifications"}});
        }
        ctx.session.forget_loaded(mdl);
        int wid = -1;
        if (ProMdlWindowGet(mdl, &wid) == PRO_TK_NO_ERROR && wid >= 0)
            ProWindowDelete(wid);
        ProError eerr = ProMdlErase(mdl);
        return ctx.ok({{"erased", eerr == PRO_TK_NO_ERROR},
                       {"name", utf8(mname)},
                       {"tk_code", static_cast<int>(eerr)}});
    }

    if (action == "purge") {
        namespace fs = std::filesystem;
        std::string wdir = req.value("work_dir", "");
        fs::path dir;
        if (wdir.empty()) {
            ProPath cwd = {};
            ProDirectoryCurrentGet(cwd);
            dir = fs::path(cwd);
        } else {
            dir = fs::path(wide(wdir));
        }
        std::error_code ec;
        if (!fs::is_directory(dir, ec))
            return ctx.err("VALIDATION_ERROR", "work_dir is not an existing directory: " + wdir);

        // Group versioned Creo files <base>.<ver> and remove all but the highest version
        std::map<std::wstring, std::vector<std::pair<int, fs::path>>> groups;
        for (const auto &entry : fs::directory_iterator(dir, ec)) {
            if (!entry.is_regular_file(ec))
                continue;
            std::wstring fn = entry.path().filename().wstring();
            size_t dot = fn.rfind(L'.');
            if (dot == std::wstring::npos || dot + 1 >= fn.size())
                continue;
            std::wstring ver_str = fn.substr(dot + 1);
            if (!std::all_of(ver_str.begin(), ver_str.end(),
                             [](wchar_t c) { return c >= L'0' && c <= L'9'; }))
                continue;
            std::wstring base = fn.substr(0, dot);
            std::wstring base_low = base;
            for (auto &c : base_low)
                c = towlower(c);
            if (base_low.size() < 4)
                continue;
            std::wstring ext = base_low.substr(base_low.size() - 4);
            if (ext != L".prt" && ext != L".asm" && ext != L".drw")
                continue;
            groups[base_low].push_back({_wtoi(ver_str.c_str()), entry.path()});
        }

        int deleted = 0;
        uint64_t freed = 0;
        for (auto &[base, list] : groups) {
            if (list.size() <= 1)
                continue;
            std::sort(list.begin(), list.end(),
                      [](const auto &a, const auto &b) { return a.first < b.first; });
            for (size_t i = 0; i + 1 < list.size(); ++i) {
                std::error_code sz_ec, rm_ec;
                auto sz = fs::file_size(list[i].second, sz_ec);
                if (fs::remove(list[i].second, rm_ec)) {
                    deleted++;
                    if (!sz_ec)
                        freed += sz;
                }
            }
        }
        return ctx.ok({{"work_dir", utf8(dir.wstring())},
                       {"deleted_files", deleted},
                       {"freed_bytes", freed}});
    }

    if (action == "restore_checkpoint") {
        namespace fs = std::filesystem;
        std::string target = req.value("target", "");
        std::string ckpt = req.value("checkpoint_file", "");
        if (target.empty() || ckpt.empty())
            return ctx.err("VALIDATION_ERROR",
                           "target and checkpoint_file are required for restore_checkpoint");
        std::wstring raw_path, mname;
        ProMdlType mt = PRO_MDL_PART;
        DaemonSessionState::parse_target_spec(target, raw_path, mname, mt);
        fs::path ckpt_p(wide(ckpt));
        std::error_code ec;
        if (!fs::is_regular_file(ckpt_p, ec))
            return ctx.err("VALIDATION_ERROR", "checkpoint_file not found: " + ckpt);

        // Erase in-session dirty model
        ProMdlName mn = {};
        wcscpy_s(mn, PRO_MDLNAME_SIZE, mname.c_str());
        ProMdl existing = nullptr;
        ProMdlfileType ft = (mt == PRO_MDL_ASSEMBLY) ? PRO_MDLFILE_ASSEMBLY : PRO_MDLFILE_PART;
        if (ProMdlnameInit(mn, ft, &existing) == PRO_TK_NO_ERROR && existing) {
            ctx.session.forget_loaded(existing);
            ProMdlErase(existing);
        }

        // Copy checkpoint back to target path (overwrite latest or base file)
        std::wstring dest_disk = DaemonSessionState::resolve_disk_file(raw_path);
        if (dest_disk.empty())
            dest_disk = raw_path;
        fs::path dest_p(dest_disk);
        fs::create_directories(dest_p.parent_path(), ec);
        if (!fs::copy_file(ckpt_p, dest_p, fs::copy_options::overwrite_existing, ec)) {
            return ctx.err("UNKNOWN_OUTCOME",
                           "Failed to restore checkpoint file: " + ec.message(),
                           "restore_checkpoint");
        }

        // Reload and regenerate to prove valid state
        ProMdl reloaded = nullptr;
        bool loaded_by_daemon = false;
        std::string errmsg;
        ProError lerr =
            ctx.session.resolve_or_load_model(utf8(dest_p.wstring()), reloaded, loaded_by_daemon,
                                              errmsg);
        if (lerr != PRO_TK_NO_ERROR || !reloaded)
            return ctx.err("UNKNOWN_OUTCOME", "Reload after checkpoint restore failed: " + errmsg,
                           "restore_checkpoint", static_cast<int>(lerr));
        ProSolidRegenerate(static_cast<ProSolid>(reloaded), PRO_REGEN_NO_FLAGS);
        FastSummaryResult fs_res = compute_fast_summary(reloaded, &ctx.session);
        return ctx.ok({{"restored", true},
                       {"model",
                        {{"name", fs_res.model_name},
                         {"type", fs_res.model_type},
                         {"path", fs_res.origin_path},
                         {"state_hash", fs_res.state_hash}}},
                       {"summary", fs_res.to_summary_json()},
                       {"fingerprint", fs_res.to_fingerprint_json()}});
    }

    return ctx.err("VALIDATION_ERROR", "Unsupported session action: " + action);
}

J handle_v2_fast_inspect(JobContext &ctx, const J &req) {
    const std::string target = req.value("target", "");
    const std::string level = req.value("level", "summary");
    if (target.empty())
        return ctx.err("VALIDATION_ERROR", "target is required for v2_fast_inspect");

    ctx.set_stage("inspect_load");
    const auto t_load0 = std::chrono::steady_clock::now();
    ProMdl mdl = nullptr;
    bool loaded_by_daemon = false;
    std::string errmsg;
    ProError err = ctx.session.resolve_or_load_model(target, mdl, loaded_by_daemon, errmsg);
    if (err != PRO_TK_NO_ERROR || !mdl)
        return ctx.err("VALIDATION_ERROR", errmsg, "inspect_load", static_cast<int>(err));
    const long long load_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                                  std::chrono::steady_clock::now() - t_load0)
                                  .count();

    // Fast-path for level=="topology" cache hit: validate via 2-RPC fast_sig (~2ms) and skip 32ms mass query!
    std::shared_ptr<ModelTopologyEntry> prehit_topo;
    uint64_t fast_sig = 0;
    FastSummaryResult summary;
    if (level == "topology") {
        fast_sig = compute_fast_model_sig(mdl);
        if (auto hit = ctx.session.find_topo_cache_by_sig(mdl, fast_sig)) {
            if (hit->cached_summary) {
                prehit_topo = hit;
                summary = *hit->cached_summary;
            }
        }
    }
    if (!prehit_topo) {
        ctx.set_stage("inspect_summary");
        summary = compute_fast_summary(mdl, &ctx.session);
    }

    J data = {
        {"level", level},
        {"model",
         {{"name", summary.model_name},
          {"type", summary.model_type},
          {"path", summary.origin_path},
          {"state_hash", summary.state_hash}}},
        {"state_hash", summary.state_hash},
        {"units_length", summary.units_length},
        {"accuracy_mm", summary.accuracy_mm},
        {"accuracy_type", summary.accuracy_type},
        {"external_refs_count", summary.external_refs_count},
        {"summary", summary.to_summary_json()},
        {"fingerprint", summary.to_fingerprint_json()},
        {"disk_written_bytes", 0},
    };

    if (level == "summary") {
        data["solid"] = summary.solid;
        data["volume_mm3"] = std::round(summary.volume_mm3 * 10000.0) / 10000.0;
        data["surface_area_mm2"] = std::round(summary.area_mm2 * 10000.0) / 10000.0;
        data["bbox_mm"] = J::array({std::round(summary.bbox_mm[0] * 10000.0) / 10000.0,
                                    std::round(summary.bbox_mm[1] * 10000.0) / 10000.0,
                                    std::round(summary.bbox_mm[2] * 10000.0) / 10000.0});
        data["bbox_min"] = J::array({std::round(summary.bbox_min[0] * 10000.0) / 10000.0,
                                     std::round(summary.bbox_min[1] * 10000.0) / 10000.0,
                                     std::round(summary.bbox_min[2] * 10000.0) / 10000.0});
        data["bbox_max"] = J::array({std::round(summary.bbox_max[0] * 10000.0) / 10000.0,
                                     std::round(summary.bbox_max[1] * 10000.0) / 10000.0,
                                     std::round(summary.bbox_max[2] * 10000.0) / 10000.0});
        data["bodies_count"] = summary.bodies_total;
        data["active_bodies_count"] = summary.active_bodies;
        data["features_total"] = summary.features_total;
        data["features_active"] = summary.features_active;
        data["features_suppressed"] = summary.features_suppressed;
        data["features_failed"] = summary.features_failed;
        data["features_incomplete"] = summary.features_incomplete;
        data["other_feature_count"] = summary.other_feature_count;
        data["feature_type_counts"] = summary.feature_type_counts;
        data["prof_ms"] = {{"load", load_ms},
                           {"mass", summary.prof_mass_ms},
                           {"meta", summary.prof_meta_ms},
                           {"feats", summary.prof_feats_ms}};
        return ctx.ok(std::move(data));
    }

    if (level == "tree") {
        ctx.set_stage("inspect_tree");
        int page = std::max(1, req.value("page", 1));
        int limit = std::clamp(req.value("limit", 50), 1, 200);
        int offset = (page - 1) * limit;
        bool include_dims = req.value("include_dims", false);
        bool include_deps = req.value("include_deps", false);
        std::string type_filter, status_filter;
        if (req.contains("filter") && req["filter"].is_object()) {
            type_filter = req["filter"].value("type_name", "");
            status_filter = req["filter"].value("status", "");
        }

        // Fast paginated slice using 1-shot ProSolidFeatstatusGet + feat_type_cache!
        int *feat_ids = nullptr;
        ProFeatStatus *feat_statuses = nullptr;
        int num_feats = 0;
        ProArrayAlloc(0, sizeof(int), 1, reinterpret_cast<ProArray *>(&feat_ids));
        ProArrayAlloc(0, sizeof(ProFeatStatus), 1, reinterpret_cast<ProArray *>(&feat_statuses));
        if (ProSolidFeatstatusGet(static_cast<ProSolid>(mdl), &feat_ids, &feat_statuses,
                                  &num_feats) == PRO_TK_NO_ERROR &&
            feat_ids && feat_statuses) {
            auto &ft_map = ctx.session.feat_type_cache[mdl];
            J items = J::array();
            int matched = 0;
            for (int i = 0; i < num_feats; ++i) {
                int fid = feat_ids[i];
                ProFeatStatus fs = feat_statuses[i];
                std::string sname = feat_status_str(fs);
                if (!status_filter.empty() && sname != status_filter)
                    continue;
                int ftype_int = -1;
                auto it = ft_map.find(fid);
                if (it != ft_map.end())
                    ftype_int = it->second;
                if (!type_filter.empty()) {
                    if (ftype_int < 0) {
                        ProFeature fh = {PRO_FEATURE, fid, mdl};
                        ProFeattype ft = PRO_FEAT_FIRST_FEAT;
                        if (ProFeatureTypeGet(&fh, &ft) == PRO_TK_NO_ERROR)
                            ftype_int = ft_map[fid] = static_cast<int>(ft);
                    }
                    if (feat_type_name(ftype_int) != type_filter)
                        continue;
                }
                int idx = matched++;
                if (idx < offset || static_cast<int>(items.size()) >= limit)
                    continue;
                ProFeature fh = {PRO_FEATURE, fid, mdl};
                if (ftype_int < 0) {
                    ProFeattype ft = PRO_FEAT_FIRST_FEAT;
                    if (ProFeatureTypeGet(&fh, &ft) == PRO_TK_NO_ERROR)
                        ftype_int = ft_map[fid] = static_cast<int>(ft);
                }
                ProName fname = {};
                std::string name_utf8;
                if (ProModelitemNameGet(&fh, fname) == PRO_TK_NO_ERROR)
                    name_utf8 = utf8(fname);
                J item = {
                    {"id", fid},
                    {"name", name_utf8},
                    {"type_id", ftype_int},
                    {"type_name", feat_type_name(ftype_int)},
                    {"status", sname},
                    {"incomplete", false},
                    {"suppressed", sname == "suppressed"},
                };
                if (include_dims) {
                    L2DimVisitCtx dctx;
                    ProFeatureDimensionVisit(&fh, l2_dim_cb, nullptr, &dctx);
                    item["dims"] = std::move(dctx.dims);
                }
                if (include_deps) {
                    int *parents = nullptr;
                    int pcount = 0;
                    J parr = J::array();
                    if (ProFeatureParentsGet(&fh, &parents, &pcount) == PRO_TK_NO_ERROR &&
                        parents) {
                        for (int p = 0; p < pcount; ++p)
                            parr.push_back(parents[p]);
                        ProArrayFree(reinterpret_cast<ProArray *>(&parents));
                    }
                    item["parents"] = std::move(parr);
                }
                items.push_back(std::move(item));
            }
            ProArrayFree(reinterpret_cast<ProArray *>(&feat_ids));
            ProArrayFree(reinterpret_cast<ProArray *>(&feat_statuses));
            data["page"] = page;
            data["limit"] = limit;
            data["total"] = matched;
            data["total_items"] = matched;
            data["has_more"] = (offset + static_cast<int>(items.size())) < matched;
            data["items"] = std::move(items);
            return ctx.ok(std::move(data));
        }
        if (feat_ids)
            ProArrayFree(reinterpret_cast<ProArray *>(&feat_ids));
        if (feat_statuses)
            ProArrayFree(reinterpret_cast<ProArray *>(&feat_statuses));

        L2FeatCollector col;
        col.include_dims = include_dims;
        col.include_deps = include_deps;
        col.offset = offset;
        col.limit = limit;
        col.type_filter = type_filter;
        col.status_filter = status_filter;
        ProSolidFeatVisit(static_cast<ProSolid>(mdl), l2_feat_visit_cb, nullptr, &col);
        data["page"] = page;
        data["limit"] = limit;
        data["total"] = col.matched_total;
        data["total_items"] = col.matched_total;
        data["has_more"] = (col.offset + static_cast<int>(col.items.size())) < col.matched_total;
        data["items"] = std::move(col.items);
        return ctx.ok(std::move(data));
    }

    if (level == "topology") {
        ctx.set_stage("inspect_topology");
        bool cache_hit = false;
        std::shared_ptr<ModelTopologyEntry> topo;
        if (prehit_topo) {
            topo = prehit_topo;
            cache_hit = true;
        } else {
            topo = get_or_build_topology(ctx.session, mdl, summary.state_hash, cache_hit, true,
                                         true, fast_sig, &summary);
        }

        int page = std::max(1, req.value("page", 1));
        int limit = std::clamp(req.value("limit", 50), 1, 200);
        int offset = (page - 1) * limit;

        // Optional filters
        std::string f_role, f_type, f_feature;
        bool has_normal_filter = false;
        double f_normal[3] = {0, 0, 0};
        double tol_deg = 2.0;
        if (req.contains("filter") && req["filter"].is_object()) {
            const J &flt = req["filter"];
            f_role = flt.value("role", "");
            f_type = flt.value("type", "");
            f_feature = flt.value("feature", "");
            tol_deg = flt.value("tol_deg", 2.0);
            if (flt.contains("normal") && flt["normal"].is_array() && flt["normal"].size() == 3) {
                has_normal_filter = true;
                for (int k = 0; k < 3; ++k)
                    f_normal[k] = flt["normal"][k].get<double>();
                double nlen = std::sqrt(f_normal[0] * f_normal[0] + f_normal[1] * f_normal[1] +
                                        f_normal[2] * f_normal[2]);
                if (nlen > 1e-9)
                    for (int k = 0; k < 3; ++k) f_normal[k] /= nlen;
            }
        }
        const double cos_tol = std::cos(tol_deg * 3.14159265358979323846 / 180.0);

        J surfs_json = J::array();
        int matched = 0;
        for (const auto &sf : topo->surfaces) {
            if (!f_role.empty() && sf.role != f_role)
                continue;
            if (!f_type.empty() && sf.type != f_type)
                continue;
            if (!f_feature.empty() && sf.feature_name != f_feature)
                continue;
            if (has_normal_filter) {
                if (!sf.has_normal)
                    continue;
                double d = sf.normal[0] * f_normal[0] + sf.normal[1] * f_normal[1] +
                           sf.normal[2] * f_normal[2];
                if (d < cos_tol)
                    continue;
            }
            int idx = matched++;
            if (idx < offset || static_cast<int>(surfs_json.size()) >= limit)
                continue;
            J sj = {
                {"id", sf.id},
                {"type", sf.type},
                {"area_mm2", std::round(sf.area_mm2 * 10000.0) / 10000.0},
                {"orient", sf.orient},
                {"role", sf.role},
                {"is_inner", sf.is_inner},
                {"occlusion_ratio", std::round(sf.occlusion_ratio * 1000.0) / 1000.0},
                {"feature_id", sf.feature_id},
                {"feature_name", sf.feature_name},
                {"feature_type", sf.feature_type},
                {"bbox_min", {sf.bbox.lo[0], sf.bbox.lo[1], sf.bbox.lo[2]}},
                {"bbox_max", {sf.bbox.hi[0], sf.bbox.hi[1], sf.bbox.hi[2]}},
            };
            if (sf.has_normal)
                sj["normal"] = {sf.normal[0], sf.normal[1], sf.normal[2]};
            if (sf.has_axis) {
                sj["axis"] = {sf.axis[0], sf.axis[1], sf.axis[2]};
                sj["origin"] = {sf.origin[0], sf.origin[1], sf.origin[2]};
                if (sf.radius_mm > 0.0)
                    sj["radius_mm"] = sf.radius_mm;
            }
            surfs_json.push_back(std::move(sj));
        }

        // Spatial near query: BVH coarse Top-16 candidate edges -> exact ProEdgeParamEval!
        J near_edges = J::array();
        double query_pt[3] = {0, 0, 0};
        bool has_near = false;
        if (req.contains("near")) {
            if (req["near"].is_array() && req["near"].size() == 3) {
                has_near = true;
                for (int k = 0; k < 3; ++k) query_pt[k] = req["near"][k].get<double>();
            } else if (req["near"].is_object() && req["near"].contains("point") &&
                       req["near"]["point"].is_array() && req["near"]["point"].size() == 3) {
                has_near = true;
                for (int k = 0; k < 3; ++k) query_pt[k] = req["near"]["point"][k].get<double>();
            }
        }
        if (has_near && !topo->edge_bvh.empty()) {
            double s = summary.mm_scale;
            std::vector<int> top16 =
                topo->edge_bvh.query_nearest_k(topo->edge_boxes, query_pt[0], query_pt[1],
                                               query_pt[2], 16);
            struct EdgeDist {
                double dist;
                int idx;
                double cp[3];
            };
            std::vector<EdgeDist> refined;
            refined.reserve(top16.size());
            for (int eidx : top16) {
                const TopoEdge &te = topo->edges[static_cast<size_t>(eidx)];
                double best_d = std::sqrt(
                    te.bbox.dist_sq_to_point(query_pt[0], query_pt[1], query_pt[2]));
                double best_cp[3] = {te.midpoint[0], te.midpoint[1], te.midpoint[2]};

                if (te.geom_kind == TopoEdge::kLine) {
                    // Exact analytic point-to-segment distance in local memory (0 RPC!)
                    double ab[3] = {te.end2[0] - te.end1[0], te.end2[1] - te.end1[1],
                                    te.end2[2] - te.end1[2]};
                    double ap[3] = {query_pt[0] - te.end1[0], query_pt[1] - te.end1[1],
                                    query_pt[2] - te.end1[2]};
                    double ab2 = ab[0] * ab[0] + ab[1] * ab[1] + ab[2] * ab[2];
                    double t = (ab2 > 1e-12)
                                   ? std::clamp((ap[0] * ab[0] + ap[1] * ab[1] + ap[2] * ab[2]) / ab2,
                                                0.0, 1.0)
                                   : 0.0;
                    for (int k = 0; k < 3; ++k)
                        best_cp[k] = te.end1[k] + t * ab[k];
                    double dx = best_cp[0] - query_pt[0], dy = best_cp[1] - query_pt[1],
                           dz = best_cp[2] - query_pt[2];
                    best_d = std::sqrt(dx * dx + dy * dy + dz * dz);
                } else if (te.geom_kind == TopoEdge::kCircle) {
                    // Exact analytic point-to-3D-circle distance in local memory (0 RPC!)
                    double d[3] = {query_pt[0] - te.center[0], query_pt[1] - te.center[1],
                                   query_pt[2] - te.center[2]};
                    double dn = d[0] * te.plane_normal[0] + d[1] * te.plane_normal[1] +
                                d[2] * te.plane_normal[2];
                    double p[3] = {d[0] - dn * te.plane_normal[0], d[1] - dn * te.plane_normal[1],
                                   d[2] - dn * te.plane_normal[2]};
                    double pl = std::sqrt(p[0] * p[0] + p[1] * p[1] + p[2] * p[2]);
                    if (pl > 1e-12) {
                        for (int k = 0; k < 3; ++k)
                            best_cp[k] = te.center[k] + te.radius_mm * (p[k] / pl);
                    } else {
                        // Query lies on circle axis; pick any unit vector orthogonal to normal
                        double arb[3] = {std::fabs(te.plane_normal[0]) < 0.9 ? 1.0 : 0.0,
                                         std::fabs(te.plane_normal[0]) < 0.9 ? 0.0 : 1.0, 0.0};
                        double w[3] = {te.plane_normal[1] * arb[2] - te.plane_normal[2] * arb[1],
                                       te.plane_normal[2] * arb[0] - te.plane_normal[0] * arb[2],
                                       te.plane_normal[0] * arb[1] - te.plane_normal[1] * arb[0]};
                        double wl = std::sqrt(w[0] * w[0] + w[1] * w[1] + w[2] * w[2]);
                        if (wl > 1e-12)
                            for (int k = 0; k < 3; ++k)
                                best_cp[k] = te.center[k] + te.radius_mm * (w[k] / wl);
                    }
                    double dx = best_cp[0] - query_pt[0], dy = best_cp[1] - query_pt[1],
                           dz = best_cp[2] - query_pt[2];
                    best_d = std::sqrt(dx * dx + dy * dy + dz * dz);
                } else if (te.geom_kind == TopoEdge::kArc) {
                    // Exact analytic point-to-3D-arc distance in local memory (0 RPC!)
                    double d[3] = {query_pt[0] - te.center[0], query_pt[1] - te.center[1],
                                   query_pt[2] - te.center[2]};
                    double x = d[0] * te.axis_v1[0] + d[1] * te.axis_v1[1] + d[2] * te.axis_v1[2];
                    double y = d[0] * te.axis_v2[0] + d[1] * te.axis_v2[1] + d[2] * te.axis_v2[2];
                    double span = te.end_angle - te.start_angle;
                    if (span < 0.0) span += 2.0 * kPi;
                    if (span > 2.0 * kPi) span = 2.0 * kPi;
                    bool in_arc = false;
                    double ang = te.start_angle;
                    if (x * x + y * y > 1e-18) {
                        ang = std::atan2(y, x);
                        double rel = std::fmod(ang - te.start_angle, 2.0 * kPi);
                        if (rel < 0.0) rel += 2.0 * kPi;
                        if (rel <= span)
                            in_arc = true;
                    }
                    auto eval_arc_pt = [&](double a, double out[3]) {
                        double ca = std::cos(a), sa = std::sin(a);
                        for (int k = 0; k < 3; ++k)
                            out[k] = te.center[k] + te.radius_mm * (ca * te.axis_v1[k] + sa * te.axis_v2[k]);
                    };
                    auto dist3 = [&](const double p[3]) {
                        double dx = p[0] - query_pt[0], dy = p[1] - query_pt[1], dz = p[2] - query_pt[2];
                        return std::sqrt(dx * dx + dy * dy + dz * dz);
                    };
                    if (in_arc) {
                        eval_arc_pt(ang, best_cp);
                        best_d = dist3(best_cp);
                    } else {
                        double p0[3], p1[3];
                        eval_arc_pt(te.start_angle, p0);
                        eval_arc_pt(te.end_angle, p1);
                        double d0 = dist3(p0), d1 = dist3(p1);
                        if (d0 <= d1) {
                            memcpy(best_cp, p0, sizeof(best_cp));
                            best_d = d0;
                        } else {
                            memcpy(best_cp, p1, sizeof(best_cp));
                            best_d = d1;
                        }
                    }
                } else {
                    // General spline/bspline edge: exact ProEdgeParamEval on Top-16 candidate only
                    ProEdge edge_h = nullptr;
                    if (ProEdgeInit(static_cast<ProSolid>(mdl), te.id, &edge_h) == PRO_TK_NO_ERROR &&
                        edge_h) {
                        ProVector qv = {query_pt[0] / s, query_pt[1] / s, query_pt[2] / s};
                        double param = 0.5;
                        if (ProEdgeParamEval(edge_h, qv, &param) == PRO_TK_NO_ERROR) {
                            param = std::clamp(param, 0.0, 1.0);
                            ProVector ep = {};
                            if (ProEdgeXyzdataEval(edge_h, param, ep, nullptr, nullptr, nullptr) ==
                                PRO_TK_NO_ERROR) {
                                double ex = ep[0] * s, ey = ep[1] * s, ez = ep[2] * s;
                                double dx = ex - query_pt[0], dy = ey - query_pt[1],
                                       dz = ez - query_pt[2];
                                best_d = std::sqrt(dx * dx + dy * dy + dz * dz);
                                best_cp[0] = ex;
                                best_cp[1] = ey;
                                best_cp[2] = ez;
                            }
                        }
                    }
                }
                refined.push_back({best_d, eidx, {best_cp[0], best_cp[1], best_cp[2]}});
            }
            std::sort(refined.begin(), refined.end(),
                      [](const EdgeDist &a, const EdgeDist &b) { return a.dist < b.dist; });
            for (const auto &r : refined) {
                const TopoEdge &te = topo->edges[static_cast<size_t>(r.idx)];
                J ej = {
                    {"id", te.id},
                    {"curve_type", te.curve_type},
                    {"length_mm", std::round(te.length_mm * 10000.0) / 10000.0},
                    {"distance_mm", std::round(r.dist * 10000.0) / 10000.0},
                    {"closest_point", {r.cp[0], r.cp[1], r.cp[2]}},
                    {"feature_id", te.feature_id},
                };
                if (te.radius_mm > 0.0)
                    ej["radius_mm"] = std::round(te.radius_mm * 10000.0) / 10000.0;
                near_edges.push_back(std::move(ej));
            }
        }

        data["cache_hit"] = cache_hit;
        data["build_ms"] = topo->build_ms;
        data["surfaces_count"] = topo->surfaces.size();
        data["edges_count"] = topo->edges.size();
        data["triangles_count"] = topo->triangles.size();
        data["page"] = page;
        data["limit"] = limit;
        data["total"] = matched;
        data["total_items"] = matched;
        data["items"] = surfs_json;
        data["surfaces"] = std::move(surfs_json);
        if (has_near)
            data["near_edges"] = std::move(near_edges);
        return ctx.ok(std::move(data));
    }

    if (level == "mass") {
        ctx.set_stage("inspect_mass");
        ProMassProperty mp = {};
        ProError merr = ProSolidMassPropertyWithDensityGet(
            static_cast<ProSolid>(mdl), nullptr, PRO_MP_DENS_USE_IF_MISSING, 1.0, &mp);
        if (merr != PRO_TK_NO_ERROR)
            return ctx.err("VALIDATION_ERROR", "Mass property query failed", "inspect_mass",
                           static_cast<int>(merr));
        double s = summary.mm_scale;
        data["mass_properties"] = {
            {"volume_mm3", mp.volume * s * s * s},
            {"surface_area_mm2", mp.surface_area * s * s},
            {"density", mp.density},
            {"mass", mp.mass},
            {"center_of_gravity_mm",
             {mp.center_of_gravity[0] * s, mp.center_of_gravity[1] * s,
              mp.center_of_gravity[2] * s}},
        };
        return ctx.ok(std::move(data));
    }

    if (level == "interference") {
        ctx.set_stage("inspect_interference");
        ProMdlType mt = PRO_MDL_PART;
        ProMdlTypeGet(mdl, &mt);
        if (mt != PRO_MDL_ASSEMBLY)
            return ctx.err("VALIDATION_ERROR",
                           "Interference inspection requires an assembly target.");
        ProInterferenceInfo *info = nullptr;
        ProError ierr = ProFitGlobalinterferenceCompute(
            static_cast<ProAssembly>(mdl), PRO_FIT_PART, PRO_B_FALSE, PRO_B_FALSE, PRO_B_TRUE,
            &info);
        if (ierr != PRO_TK_NO_ERROR)
            return ctx.err("REGEN_FAILED", "Global interference check failed",
                           "inspect_interference", static_cast<int>(ierr));
        J pairs = J::array();
        int n = 0;
        if (info && ProArraySizeGet(reinterpret_cast<ProArray>(info), &n) == PRO_TK_NO_ERROR) {
            double s = summary.mm_scale;
            for (int i = 0; i < n; ++i) {
                double vol = 0.0;
                ProError verr = ProFitInterferencevolumeCompute(info[i].interf_data, &vol);
                ProModelitem m1 = {}, m2 = {};
                ProSelectionModelitemGet(info[i].part_1, &m1);
                ProSelectionModelitemGet(info[i].part_2, &m2);
                ProMdlName n1 = {}, n2 = {};
                if (m1.owner) ProMdlMdlnameGet(m1.owner, n1);
                if (m2.owner) ProMdlMdlnameGet(m2.owner, n2);
                pairs.push_back({
                    {"part_1", utf8(n1)},
                    {"part_2", utf8(n2)},
                    {"volume_mm3", verr == PRO_TK_NO_ERROR ? vol * s * s * s : -1.0},
                    {"volume_error_code", static_cast<int>(verr)},
                });
            }
            ProInterferenceInfoProarrayFree(info);
        }
        data["interference_count"] = pairs.size();
        data["items"] = std::move(pairs);
        return ctx.ok(std::move(data));
    }

    return ctx.err("VALIDATION_ERROR", "Unsupported inspect level: " + level);
}

} // namespace creov2
