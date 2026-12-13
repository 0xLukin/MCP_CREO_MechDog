"""Built-in industrial CAD engineering knowledge base served via creo://guide/{topic} and creo_guide tool.

Zero resident token tax: all detailed executable examples, injection-molding rules, and Creo
regeneration troubleshooting decision trees are loaded strictly on demand.
"""

from __future__ import annotations

import json
from typing import Any

from creo_v2.domain.errors import CreoV2Error, ErrorCode
from creo_v2.domain.tolerances import (
    M_SCREW_BOSS_TABLE,
    MATERIAL_SHRINKAGE_PCT,
    PLASTIC_TOLERANCE_TABLE,
)

GUIDE_TOPICS: tuple[str, ...] = (
    "dsl_ops",
    "selector_v2",
    "plastic_process",
    "tolerance_table",
    "toy_macros",
    "error_recovery",
    "sop",
    "astra_prompt",
)

_OP_EXAMPLES: dict[str, str] = {
    # --- Core Part Native Ops (32 ops aligned with C++ v2_exec.cpp) ---
    "extrude": (
        "op: extrude\nlabel: body_main\nplane: TOP\n"
        "profile: {type: rect, cx: 0.0, cy: 0.0, w: 26.8, h: 31.1}\n"
        "depth_mm: 14.0\ndraft_angle: 1.5  # optional: depth_type: to_surface|to_next|through_all, to_surface_ref"
    ),
    "revolve": (
        "op: revolve\nlabel: wheel_hub\nplane: FRONT\nangle_deg: 360.0\naxis: y\n"
        "profile: {type: polygon, points: [[2.0,0],[12.0,0],[12.0,4.0],[2.0,4.0]]}"
    ),
    "revolve_cut": (
        "op: revolve_cut\nlabel: bore_groove\nplane: FRONT\nangle_deg: 360.0\naxis: y\n"
        "profile: {type: rect, cx: 4.0, cy: 2.0, w: 1.5, h: 1.2}"
    ),
    "blend": (
        "op: blend\nlabel: cowl_loft\nsections: ['@sec_base', '@sec_top']\ninterpolation: smooth"
    ),
    "draft": (
        "op: draft\nlabel: outer_draft\nangle_deg: 1.5\npull_dir: [0,0,1]\n"
        "selector: {select: face, where: {feature: '@body_main', role: side}, cardinality: many}"
    ),
    "round": (
        "op: round\nlabel: outer_fillet\nradius_mm: 2.0\n"
        "selector: {select: edge, where: {feature: '@body_main', role: top}, cardinality: many}"
    ),
    "shell": (
        "op: shell\nlabel: shell_main\nthickness_mm: 1.4\n"
        "open_faces: [{select: face, where: {feature: '@body_main', role: bottom}, cardinality: one}]"
    ),
    "split_body": (
        "op: split_body\nlabel: split_lr\nsplit_plane: RIGHT  # or '@datum_split' / Selector v2 face/quilt"
    ),
    "remove_body": "op: remove_body\nlabel: keep_left\nkeep_body_id: 1  # or body_id / body_ids: [2]",
    "split_bodies": (
        "op: split_bodies\noutput_dir: parts/split\nmode: independent\nassemble_into: asm/main.asm"
    ),
    "mirror_part": (
        "op: mirror_part\noutput_path: parts/shell_r.prt\nmirror_plane: RIGHT\n"
        "mode: shell_pair_mirror\nstrategy: auto"
    ),
    "replace_surface": (
        "op: replace_surface\nlabel: match_cowl\n"
        "target_face: {select: face, where: {feature: '@body_main', role: top}, cardinality: one}\n"
        "replacement: {select: face, where: {feature: '@surf_outer'}, cardinality: one}"
    ),
    "pattern": (
        "op: pattern\nlabel: vent_pat\nfeature: '@vent_slot'\n"
        "direction: [1,0,0]\nspacing_mm: 3.0\ncount: 4  # or pattern_type: axis, axis: '@axis_z', angle_deg: 90"
    ),
    "mirror_feature": (
        "op: mirror_feature\nlabel: mir_boss\nfeature: '@boss_fl'\nmirror_plane: RIGHT\nkeep_original: true"
    ),
    "datum_point": "op: datum_point\nlabel: pt_hinge\npoint: [12.0, 0.0, 6.0]\nname: PNT_HINGE",
    "set_parameter": "op: set_parameter\nvalues: {MATERIAL_NOTE: 'ABS_757', SHRINK_PCT: 0.5}",
    "modify_dim": (
        "op: modify_dim\nlabel: tune_pin\nfeature: '@pin_fl_pin'\n"
        "symbol: d3\ndelta_mm: -0.05  # or value_mm: 1.95; batch via values: [{...}]"
    ),
    "suppress": "op: suppress\ntarget: '@temp_rib'\ninclude_dependencies: true",
    "resume": "op: resume\ntarget: '@temp_rib'",
    "delete_feature": "op: delete_feature\ntarget: '@obsolete_cut'\ninclude_dependencies: true",
    "import_geometry": "op: import_geometry\nlabel: imp_scan\nfile_path: refs/cowl.stp\nformat: step",
    "set_accuracy": "op: set_accuracy\naccuracy_mm: 0.001",
    # --- 6 Industrial Plastic Macros (Real Geometry) ---
    "macro:boss": (
        "op: macro:boss\nlabel: boss_fl\nscrew_size: M2.0\nwall_t_mm: 1.4\npoint: [8.0, 10.0, 1.4]\n"
        "height_mm: 6.5\nrecess_below_parting_mm: 0.2\ndraft_deg: 0.8\ninner_draft_deg: 0.5\n"
        "crater_relief: true\ngussets: 4\nadd_details: true\npull_dir: [0,0,1]"
    ),
    "macro:snap_fit": (
        "op: macro:snap_fit\nlabel: snap_l\nmolding_strategy: pass_through_hole\nwall_t_mm: 1.4\n"
        "point: [10.0, 0.0, 1.4]\nbeam_len_mm: 8.5\nbeam_t_mm: 1.0\nbeam_w_mm: 3.5\n"
        "tapered: true\nengagement_mm: 0.6\nlead_angle_deg: 30.0\n"
        "shutoff_draft_deg: 5.0\nadd_shutoff_draft: true\npull_dir: [0,0,1]"
    ),
    "macro:lip_groove": (
        "op: macro:lip_groove\nlabel: shell_lip\nside: lip\nwall_t_mm: 1.4\n"
        "outer_w_mm: 26.8\nouter_h_mm: 31.1  # or contour_points: [[x,y], ...] for custom shells\n"
        "clearance_mm: 0.08\naxial_gap_mm: 0.20\nbeauty_groove_mm: 0.25"
    ),
    "macro:rib_network": (
        "op: macro:rib_network\nlabel: inner_ribs\nwall_t_mm: 1.4\nrib_t_mm: 0.75\nheight_mm: 4.0\n"
        "draft_deg: 0.8\nroot_fillet_mm: 0.3\npull_dir: [0,0,1]\n"
        "ribs: [{start: [-8.0, -4.0], end: [8.0, -4.0]}, {start: [-8.0, 4.0], end: [8.0, 4.0]}]"
    ),
    "macro:pin_hole_pair": (
        "op: macro:pin_hole_pair\nlabel: pin_front\nside: male\nfit: press_fit_pin\n"
        "nominal_dia_mm: 2.0\ncrush_ribs: 3\nbottom_gap_mm: 0.4\naxis: [0,0,1]\n"
        "draft_deg: 0.5\nchamfer_mm: 0.35"
    ),
    "macro:mating_half": "op: macro:mating_half\nlabel: pin_fl_male\npair_id: boss_fl\nside: male",
    "macro:hinge_joint": (
        "op: macro:hinge_joint\nlabel: arm_hinge\njoint_type: pin_knuckle  # or c_clip | ball_socket\n"
        "side: both\nshaft_dia_mm: 2.5\nradial_gap_mm: 0.10\naxial_gap_mm: 0.12\n"
        "hard_stop_deg: [0, 180]"
    ),
    # --- High-Level MCP Tool Executable JSON Payloads (Zero Black-Box Guesswork) ---
    "creo_assemble": (
        '{"target":"asm/car_mode.asm","create":true,"actions":['
        '{"action":"place","component":"parts/shell_l.prt","instance_name":"shell_l","constraints":[{"type":"default"}]},'
        '{"action":"place","component":"parts/arm.prt","instance_name":"arm_l",'
        '"joint":{"type":"pin","axis_ref":"@a_hinge","plane_ref":"@p_hinge","min_limit":0,"max_limit":180,"init_value":0}},'
        '{"action":"snapshot","op":"create","name":"CAR_MODE"}],'
        '"check_interference":true,'
        '"interference_allowlist":[{"pair":["shell_l","shell_r"],"max_volume_mm3":0.10,"reason":"crush_rib_press_fit"}],'
        '"verify_mating_pairs":["pin_front"]}'
    ),
    "kinematic_sweep": (
        '{"target":"asm/car_mode.asm","expected_revision":1,"actions":[],'
        '"kinematic_sweep":{"instance_name":"arm_l","start":0.0,"end":180.0,"step":15.0},'
        '"interference_allowlist":[{"pair":["shell_l","shell_r"],"max_volume_mm3":0.10,"reason":"press_fit"}]}'
    ),
    "creo_dfm": (
        '{"target":"parts/shell_l.prt","main_pull_dir":[0,0,1],"slider_dirs":[[1,0,0]],'
        '"material":"ABS","nominal_wall_mm":1.4,"surface_finish":"texture_fine",'
        '"shutoff_check":true,"shutoff_selectors":[{"select":"face","where":{"feature":"@shutoff_snap_l_hole"}}],'
        '"interference_allowlist":[{"pair":["shell_l","shell_r"],"max_volume_mm3":0.10,"reason":"press_fit"}],'
        '"render_heatmap":true}'
    ),
    "creo_export": (
        '{"target":"asm/dual_top.asm","output_dir":"dist/mold_pkg","mode":"factory_package",'
        '"bom_source_assembly":"asm/car_mode.asm","roundtrip_verify":true,'
        '"sla_preset":{"chord_height":0.015,"angle_control":0.5},'
        '"bom_metadata":{"material":"ABS","color_code":"PANTONE 294C","main_pull_dir":[0,0,1],'
        '"part_pull_dirs":{"shell_l":[0,0,1],"wheel":[1,0,0]},'
        '"interference_allowlist":[{"pair":["shell_l","shell_r"],"max_volume_mm3":0.10}]}}'
    ),
    "factory_package": (
        '{"target":"asm/dual_top.asm","output_dir":"dist/mold_pkg","mode":"factory_package",'
        '"bom_source_assembly":"asm/car_mode.asm","roundtrip_verify":true,'
        '"bom_metadata":{"material":"ABS","color_code":"WHITE","part_pull_dirs":{"shell_l":[0,0,1]}}}'
    ),
    "creo_reverse": (
        '{"mode":"video_ingest","inputs":{"backend":"auto","media_paths":["raw/teardown.mp4"],'
        '"orbit_video_path":"raw/orbit.mp4","extract_ortho_frames":true,"timeout_seconds":120}}'
    ),
    "video_ingest": (
        '{"mode":"video_ingest","inputs":{"backend":"paste","raw_payload":"{...}",'
        '"orbit_video_path":"raw/orbit.mp4","extract_ortho_frames":true}}'
    ),
    "image_trace": (
        '{"mode":"image_trace","inputs":{"image_path":".creo_v2/ingest/keyframes/front.png",'
        '"caliper_bbox_mm":[26.8,31.1],"part_id":"shell_l","save_to_skeleton":true}}'
    ),
    "caliper_blueprint": (
        '{"mode":"caliper_blueprint","inputs":{"source_is_molded_sample":true,'
        '"verify_dimensions":{"shell_wall_mm":{"value_mm":1.4,"verified":true,"criticality":"wall_draft"}},'
        '"verify_mating_pairs":["pin_front"]}}'
    ),
    "mesh_align": (
        '{"mode":"mesh_align","inputs":{"mesh_path":"raw/cowl.stl","caliper_bbox_mm":[26.8,31.1,28.2],'
        '"origin_mode":"center_xy_min_z"}}'
    ),
    "mesh_slice": (
        '{"mode":"mesh_slice","inputs":{"mesh_path":".creo_v2/ingest/cowl_aligned.stl",'
        '"axis":"z","heights_mm":[2.0,6.0,10.0],"fit_tol_mm":0.03,"part_id":"shell_l"}}'
    ),
    "fit_feedback": (
        '{"mode":"fit_feedback","inputs":{"feedbacks":[{"pair_id":"pin_front","feeling":"tight","delta_mm":0.05}]}}'
    ),
}


def _build_tolerance_table_text() -> str:
    lines = ["# 塑料玩具配合公差、材质选型与缩水率工程表 (1:1 成品名义尺寸建模，缩水仅记 BOM)"]
    for spec in PLASTIC_TOLERANCE_TABLE.values():
        r_lo, r_hi = spec.radial_clearance_mm
        a_lo, a_hi = spec.axial_clearance_mm
        lines.append(
            f"- {spec.category.value} ({spec.label}): 径向 {r_lo:+.2f}~{r_hi:+.2f}mm "
            f"(默认 {spec.default_radial_mm:+.2f}), 轴向避空 {a_lo:.2f}~{a_hi:.2f}mm; {spec.design_notes}"
        )
    shrink = ", ".join(f"{k}:{v}%" for k, v in MATERIAL_SHRINKAGE_PCT.items())
    lines.append(f"- 材质预设缩水率 (仅写 BOM，严禁 3D 放缩): {shrink}")
    screws = ", ".join(
        f"{s.screw_size}(孔Ø{s.pilot_hole_dia_mm}/外Ø{s.outer_dia_mm})"
        for s in M_SCREW_BOSS_TABLE.values()
    )
    lines.append(f"- 自攻螺丝柱标准: {screws}")
    lines.append(
        "- 老工材质搭配铁律: ABS(刚性外壳/易喷油电镀)配 POM(赛钢自润滑齿轮/阻尼转轴/耐磨扣, 避 ABS×ABS 干磨异响); "
        "PP(耐弯折活页/柔韧小扣); PVC(软胶轮胎/履带防滑); PC(高透灯罩/防爆件)。"
    )
    lines.append(
        "- SLA 手板公差补偿: 0.05mm 光敏树脂易略偏紧(+0.02~0.04mm)且脆性大于 ABS，试装卡扣/插销偏紧 0.05mm 属正常，"
        "用 creo_reverse(mode='fit_feedback') 生成 modify_dim 精准微调后再出开模包。"
    )
    return "\n".join(lines)


def _guide_content(topic: str) -> str:
    if topic == "dsl_ops":
        return (
            "# YAML/JSON DSL Ops 与高阶工具入参总览\n"
            "creo_model.ops 支持 list[dict]、YAML 字符串，亦可直接喂入 image_trace(sketch_profile) / mesh_slice(sketch_slices)。\n"
            "- 32 项已对齐 C++ 原生 op: datum_plane, datum_axis, datum_csys, datum_point, sketch, "
            "extrude, extrude_cut, revolve, revolve_cut, sweep, blend, hole, draft, round(alias:fillet), chamfer, shell, "
            "rib, pattern, mirror_feature, split_body, split_bodies, remove_body, mirror_part, replace_surface, "
            "import_geometry, set_accuracy, set_parameter, suppress, resume, delete_feature, modify_dim。\n"
            "- 7 项注塑宏: macro:boss, macro:snap_fit, macro:lip_groove, macro:rib_network, macro:pin_hole_pair, macro:mating_half, macro:hinge_joint。\n"
            "- 通用规则: 先定义 label 再用 '@label' 引用（跨事务亦支持按历史特征名反查）；extrude 完整支持 depth_type(to_surface/to_next/through_all) 与 draft_angle；"
            "可用 dry_run=True 零成本静态预检。\n"
            "- 传 op_name 查可执行范例，如 creo_guide(topic='dsl_ops', op_name='creo_assemble'|'kinematic_sweep'|'creo_dfm'|'creo_export'|'creo_reverse'|'modify_dim')。"
        )
    if topic == "selector_v2":
        return (
            "# Selector v2 唯一语义选择器（全 50+ 原生 op 通用）\n"
            "语义格式: {select: face|edge|body|datum|feature, where: {feature, role(top|bottom|side|inner|outer), "
            "normal:[x,y,z], adjacent_normals, point:[x,y,z], bbox:{min,max}, curve_type(line|arc|circle), "
            "radius_mm, length_mm, area_mm2, tol_mm:0.05, tol_deg:1.0}, cardinality: one|many, expected_count?}\n"
            "- 老工稳定选面铁律: ① 优先组合 feature:'@label' + normal/role 锚定（抗改尺寸拓扑重排）；"
            "② 曲面密集区出现 SELECTOR_AMBIGUOUS 时，从 candidates 中补 point:[x,y,z]（C++ 经 BVH 算真实点-面距离）或 bbox 限定象限；"
            "③ 裸 ID 仅允许带版本锁 {id: 42, at_revision: 7}，版本漂移离线拒 STALE_REVISION。\n"
            "- 全链路通用: hole/rib/sweep/revolve/sketch.plane_ref/datum_plane/extrude.to_surface_ref/split_body/draft/round/shell/replace_surface 均原生支持 Selector v2。"
        )
    if topic == "plastic_process":
        return (
            "# 塑料壳体双路线工艺铁律 & 外观/内构解耦规范 (part_profile='thin_shell')\n"
            "- 路线 A (推荐, Creo 开口抽壳最稳): ① set_accuracy(0.001) + 主外形实心体 → ② split_body 沿分型面拆体 → "
            "③ 定向外拔模(≥1.0°~1.5°, 晒纹件 ≥1.5°~2.5°) + 外大圆角(R_out ≥ T + 0.3mm) → ④ 选分型贴合面开口抽壳(T=1.3~1.5mm) → "
            "⑤ mirror_part(shell_pair_mirror) 生成独立可编辑对称壳坯 → ⑥ 分别加止口/BOSS/筋/压筋插销/穿孔卡扣/关节 → ⑦ 内部小拔模(0.5°~1.0°)与根部 R0.3。\n"
            "- 路线 B (封闭抽壳再拆): 主外形 → 双向外拔模 + 外大圆角(R_out ≥ T+0.3mm) → 封闭抽壳 → split_body/split_bodies 拆体 → 内构。\n"
            "- 跨事务历史感知: 增量编辑已有件时系统自动读树感知前序外拔模与外圆角，支持“先定大外形六视图比对→再抽壳→再加内构”分步迭代而不误杀。\n"
            "- 硬红线: 抽壳前必须完成外拔模且 R_out ≥ T+0.3mm，严禁抽壳前打内部 BOSS/筋/卡扣/孔；自由曲面壳体用 replace_surface 贴合外形后再抽壳。"
        )
    if topic == "tolerance_table":
        return _build_tolerance_table_text()
    if topic == "toy_macros":
        return (
            "# 6 大工业级注塑宏实战手册（全真几何下放，支持 depth_type 与自定义 pull_dir）\n"
            "- macro:boss: 自攻螺丝/定位柱；默认 add_details=True（自动生根部 R0.3 圆角 + 孔口 C0.3 倒角 + 内外壁拔模 draft_deg/inner_draft_deg），"
            "壁厚 >0.7T 阻断（设 crater_relief=True 真生成根部环形火山口减胶槽），gussets 在垂直面生成斜边梯形/三角支承筋，顶面低于分型面 0.15~0.3mm。\n"
            "- macro:snap_fit: 必填 molding_strategy='pass_through_hole'|'lifter'；tapered=True 真生成根厚尖薄变截面悬臂梁，"
            "钩头真含 lead_angle_deg(25°~35°) 导入斜面，pass_through_hole 默认 add_shutoff_draft=True 真开 shutoff_* 前后模插穿孔并加 ≥3°~5° 拔模，ABS 应变严格 <3.5%。\n"
            "- macro:lip_groove: 支持矩形盒与 contour_points 异形闭合轮廓；自动按止口公差生成径向 0.05~0.10mm、轴向避空 0.15~0.25mm 及整周全圈 0.2~0.3mm 美工线。\n"
            "- macro:rib_network: 筋厚 0.5~0.6T、顶厚 ≥0.4mm、H ≤ 3T，真生成双侧拔模(≥0.5°~1.0°)与根部 R0.3 圆角。\n"
            "- macro:pin_hole_pair / macro:mating_half: 尊重骨架 axis(X/Y/Z)，压筋紧配真生 3~4 条规整压筋 + 拔模 + 销顶/孔口 C0.3~0.5 导角 + 底隙 0.3~0.5mm。\n"
            "- macro:hinge_joint: 真正区分 pin_knuckle/pin_hinge(轴孔铰链)、c_clip(C型开口弹臂+根部圆角)、ball_socket(revolve 360° 真球头与过赤道包覆十字开槽球窝)，"
            "hard_stop_deg(单值或 [min,max]) 按三角函数在精确禁止区生成扇环物理限位挡块。\n"
            "查具体 YAML 范例请传 op_name（如 op_name='macro:snap_fit'）。"
        )
    if topic == "error_recovery":
        return (
            "# Creo 老工再生失败外科手术诊断决策树 & 11 错误码恢复指南\n"
            "【高频几何再生失败排障树】\n"
            "1. 圆角爆裂 (REGEN_FAILED on round): ① 查相邻面宽是否 < 2×R（退化全圆）→ 改小半径或拆两步先大后小；"
            "② 查尖角/切线自交 → 先倒主棱边再倒次棱边，或改用 C0.3 倒角；③ 抽壳前外圆角必保 R_out ≥ T+0.3mm。\n"
            "2. 抽壳崩壳 (REGEN_FAILED on shell): ① 检查是否漏了外拔模或存在 R < T 尖内角（必在内壁穿破自交）；"
            "② 局部过窄台阶导致 T 吞噬壁厚 → 先用 split_body 分壳走路线 A 开口抽壳，或微调局部外倒角。\n"
            "3. 草图失败/漂移: ① 轮廓微缝/自交 → 检查闭合点首尾重合与弧扫角 ≤180°；② 避免无基准约束漂移，优先对核心基准面建坐标/尺寸草图。\n"
            "4. 拔模/DFM 倒扣告警: ① 选错中性面导致越拔越宽 → 改指定分型面作 hinge_face；② 卡扣死倒扣 → 改 macro:snap_fit(molding_strategy='pass_through_hole') 省斜顶；"
            "③ 局部热节 >1.5T → 对 BOSS 开 crater_relief=true 或把筋厚收至 0.55T。\n"
            "【11 错误码快速处置】\n"
            "- VALIDATION_ERROR: 参数/工艺/同名覆盖/幂等异体/交付质量门禁阻断 → 按 fix_hint 与落盘报告逐项修模。\n"
            "- STALE_REVISION / BASELINE_DRIFT: 先 creo_inspect(summary) 刷最新 revision 后重试。\n"
            "- SELECTOR_AMBIGUOUS / SELECTOR_NOT_FOUND: 按 candidates 补 point/bbox/normal。\n"
            "- REGEN_FAILED / ASSERTION_FAILED: 事务已自动回滚(rollback.succeeded=true)，修改参数重试。\n"
            "- TOOLKIT_BUSY / DAEMON_UNAVAILABLE: 稍等或 creo_session(restart_daemon)；缺二进制调 creo_recover(action='rebuild_worker', apply=True)。\n"
            "- CAPABILITY_UNAVAILABLE: 缺 GUI/许可/可选依赖，按 fix_hint 补装或降级。\n"
            "- UNKNOWN_OUTCOME: 写锁已激活！严禁盲目重写，先 creo_recover(inspect_lock) → 再 reconcile_rollback 或 reconcile_accept。"
        )
    if topic == "sop":
        return (
            "# CAD 零基础 5 步玩具逆向开模 SOP & 工厂交付 4 重绝对硬门禁\n"
            "Step 1 拆机视频(2min 1080p, 1cm方格垫板, 圆孔一律报直径Ø, 液晶屏朝镜头停1s) + 10s 长焦(≥40cm 2x/3x)环拍 "
            "-> creo_reverse(video_ingest) 建初始骨架并抽正交帧 -> 1 分钟核销《复核清单》由 caliper_blueprint 升格 L1_HARD。\n"
            "Step 2 冻结 .creo_v2/skeleton.yaml（1:1 成品名义尺寸 + mating_pairs + 每件 main_pull_dir + 全部 L1_HARD）。\n"
            "Step 3 走塑料壳体路线 A 建对称/配对壳坯（image_trace/mesh_slice 输出可直接喂给 creo_model）-> creo_render(six_views|compare) 对照实物微调。\n"
            "Step 4 加 6 大真几何注塑宏 -> creo_render(section, exclude_parts=[...]) 查真 3D 剖面 -> creo_assemble 验三级干涉、多实例 mating_pairs 与 Pin/Slider 步进 kinematic_sweep。\n"
            "Step 5 导高精度 SLA STL 手板试装 -> 松紧偏差走 fit_feedback 生成 modify_dim 原地调参 -> 全量零件 creo_dfm(render_heatmap=True) 全绿 -> creo_export(factory_package, bom_source_assembly=...) 开模！\n"
            "【factory_package 4 重绝对硬阻断门禁（零放水）】:\n"
            "① 全部关键尺寸/配对须核销为 L1_HARD；② 全部零件须 0.001mm 绝对精度 + ASCII 合规命名 + 0 缺件；"
            "③ STEP/X_T 反向重导须 100% 封闭实心、0 开放面组、体积误差 <0.1%；④ 全量唯一零件 DFM 无 FAIL 且装配零未登记致命干涉。"
        )
    if topic == "astra_prompt":
        return (
            "# 拆机视频结构化逆向提取 Prompt（粘贴至多模态网页端，结果再贴回 creo_reverse(mode='video_ingest', inputs={backend:'paste', raw_payload:...})）\n"
            "你是资深塑料玩具模具逆向工程师。请观看拆机视频并听写全部口述卡尺读数，**仅输出单个严格合法的 JSON 代码块**（禁止多余字段）：\n"
            "1. `parts`: [{part_id(仅ASCII字母数字下划线<=31字), display_name, quantity, material(ABS|POM|PP|PVC|PC), "
            "surface_finish(polish|spark_erode|texture_fine|texture_heavy), part_profile(thin_shell|solid_mechanism|wheel_revolve|raw), "
            "main_pull_dir?:[0,0,1], symmetry_pair_of?, asymmetry_notes?, bbox_mm:[X,Y,Z]?, nominal_wall_mm?}]\n"
            "2. `dimensions`: {dim_key: {value_mm, raw_value_mm, source(audio_spoken|astra_vision|inferred), confidence(0~1), "
            "verified:false, evidence_ts:'MM:SS.s', criticality(critical_mating|envelope|wall_draft|cosmetic), part_id?, "
            "is_diameter:true|false|null, screen_value_mm?(看清卡尺屏必填), audio_value_mm?(口述值必填), notes?}}\n"
            "3. `mating_pairs`: [{pair_id, fit_category(locating_pin|press_fit_pin|moving_joint|shell_lip_groove), "
            "male_part, female_part, nominal_diameter_mm, center_xyz_mm:[x,y,z], axis:[0,0,1], parting_z_mm:0.0, verified:false}]\n"
            "4. `keyframe_hints`: [{part_id, view(front|back|left|right|top|bottom), timestamp_s, notes?}]（标出零件平放垫板最清晰的静止秒数）\n"
            "5. `kinematic_notes`: [变形/关节运动说明], `audio_track_analyzed`: true, `raw_transcript_summary`: '<=300字摘要'。\n"
            "铁律：圆孔/插销一律以直径 Ø 记且 is_diameter=true；视觉估算一律标 source='astra_vision' 且严禁冒充 caliper！"
        )
    raise CreoV2Error(
        ErrorCode.VALIDATION_ERROR,
        f"Unknown guide topic '{topic}'. Allowed: {', '.join(GUIDE_TOPICS)}.",
        stage="guide",
    )


def get_guide_text(topic: str, *, op_name: str | None = None) -> str:
    """Return concise engineering guide markdown for a topic, optionally narrowed to one op_name or tool."""
    if topic not in GUIDE_TOPICS:
        raise CreoV2Error(
            ErrorCode.VALIDATION_ERROR,
            f"Unknown guide topic '{topic}'. Allowed: {', '.join(GUIDE_TOPICS)}.",
            stage="guide",
        )
    if op_name:
        key = op_name.strip()
        if key in _OP_EXAMPLES:
            lang = "json" if _OP_EXAMPLES[key].lstrip().startswith("{") else "yaml"
            return f"# Example: {key}\n```{lang}\n{_OP_EXAMPLES[key]}\n```"
        return (
            f"No dedicated snippet for '{key}'. Available op examples: "
            f"{', '.join(sorted(_OP_EXAMPLES))}\n\n{_guide_content(topic)}"
        )
    return _guide_content(topic)


def format_guide_response(topic: str, *, op_name: str | None = None) -> dict[str, Any]:
    text = get_guide_text(topic, op_name=op_name)
    return {
        "ok": True,
        "topic": topic,
        "op_name": op_name,
        "content": text,
    }


def serialize_session_snapshot_resource(snapshot_dict: dict[str, Any]) -> str:
    return json.dumps(snapshot_dict, ensure_ascii=False, indent=2)
