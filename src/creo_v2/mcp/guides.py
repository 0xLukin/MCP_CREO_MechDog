"""Built-in concise engineering guides served via creo://guide/{topic} and creo_guide tool."""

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
    "extrude": "op: extrude\nlabel: body_main\nplane: TOP\nprofile: {type: rect, w: 26.8, h: 31.1}\ndepth_mm: 14.0",
    "draft": "op: draft\nlabel: outer_draft\nangle_deg: 1.5\npull_dir: [0,0,1]\nselector: {select: face, where: {feature: '@body_main', role: side}, cardinality: many}",
    "round": "op: round\nlabel: outer_fillet\nradius_mm: 2.0\nselector: {select: edge, where: {feature: '@body_main', role: top}, cardinality: many}",
    "shell": "op: shell\nlabel: shell_main\nthickness_mm: 1.4\nopen_faces: [{select: face, where: {feature: '@body_main', role: bottom}, cardinality: one}]",
    "split_body": "op: split_body\nlabel: split_lr\nsplit_plane: RIGHT",
    "split_bodies": "op: split_bodies\noutput_dir: parts/split\nmode: independent\nassemble_into: asm/main.asm",
    "mirror_part": "op: mirror_part\noutput_path: parts/shell_r.prt\nmirror_plane: RIGHT\nmode: shell_pair_mirror\nstrategy: auto",
    "set_accuracy": "op: set_accuracy\naccuracy_mm: 0.001",
    "macro:boss": "op: macro:boss\nlabel: boss_fl\nscrew_size: M2.0\nwall_t_mm: 1.4\npoint: [8.0, 10.0, 0.0]\nheight_mm: 6.5\nrecess_below_parting_mm: 0.2",
    "macro:snap_fit": "op: macro:snap_fit\nlabel: snap_l\nmolding_strategy: pass_through_hole\nwall_t_mm: 1.4\nengagement_mm: 0.6\nshutoff_draft_deg: 5.0",
    "macro:lip_groove": "op: macro:lip_groove\nlabel: shell_lip\nclearance_mm: 0.08\naxial_gap_mm: 0.2\nbeauty_groove_mm: 0.25",
    "macro:rib_network": "op: macro:rib_network\nlabel: inner_ribs\nwall_t_mm: 1.4\nrib_t_mm: 0.75\nheight_mm: 4.0\ndraft_deg: 0.8",
    "macro:pin_hole_pair": "op: macro:pin_hole_pair\nlabel: pin_front\nfit: press_fit_pin\nnominal_dia_mm: 2.0\ncrush_ribs: 3\nbottom_gap_mm: 0.4",
    "macro:mating_half": "op: macro:mating_half\nlabel: pin_fl_male\npair_id: boss_fl\nside: male",
    "macro:hinge_joint": "op: macro:hinge_joint\nlabel: arm_hinge\nshaft_dia_mm: 2.5\nradial_gap_mm: 0.10\naxial_gap_mm: 0.12\nhard_stop_deg: [0, 180]",
}


def _build_tolerance_table_text() -> str:
    lines = ["# 塑料玩具配合公差与缩水率标准表 (1:1 成品名义尺寸建模，缩水仅记 BOM)"]
    for spec in PLASTIC_TOLERANCE_TABLE.values():
        r_lo, r_hi = spec.radial_clearance_mm
        a_lo, a_hi = spec.axial_clearance_mm
        lines.append(
            f"- {spec.category.value} ({spec.label}): 径向 {r_lo:+.2f}~{r_hi:+.2f}mm "
            f"(默认 {spec.default_radial_mm:+.2f}), 轴向避空 {a_lo:.2f}~{a_hi:.2f}mm; {spec.design_notes}"
        )
    shrink = ", ".join(f"{k}:{v}%" for k, v in MATERIAL_SHRINKAGE_PCT.items())
    lines.append(f"- 材质预设缩水率 (仅写 BOM): {shrink}")
    screws = ", ".join(
        f"{s.screw_size}(孔Ø{s.pilot_hole_dia_mm}/外Ø{s.outer_dia_mm})"
        for s in M_SCREW_BOSS_TABLE.values()
    )
    lines.append(f"- 自攻螺丝柱标准: {screws}")
    return "\n".join(lines)


def _guide_content(topic: str) -> str:
    if topic == "dsl_ops":
        return (
            "# YAML/JSON DSL Ops\n"
            "ops 支持 list[dict] 或 YAML 字符串。每条操作含 op、可选 label 与参数。\n"
            "常用原生 op: datum_plane, sketch, extrude, extrude_cut, revolve, sweep, blend, hole, "
            "draft, round, chamfer, shell, rib, pattern, split_body, split_bodies, remove_body, "
            "mirror_part, replace_surface, set_accuracy, modify_dim。\n"
            "塑料宏: macro:boss, macro:snap_fit, macro:lip_groove, macro:rib_network, "
            "macro:pin_hole_pair, macro:mating_half, macro:hinge_joint。\n"
            "规则: 先定义 label 再用 '@label' 引用（禁前向引用）；可用 dry_run=True 零成本静态预检。"
        )
    if topic == "selector_v2":
        return (
            "# Selector v2 唯一语义选择器\n"
            "语义格式: {select: face|edge|body|datum|feature, where: {feature, role(top|bottom|side|inner|outer), "
            "normal:[x,y,z], adjacent_normals, point:[x,y,z], bbox:{min,max}, curve_type(line|arc|circle), "
            "radius_mm, length_mm, area_mm2, tol_mm:0.05, tol_deg:1.0}, cardinality: one|many, expected_count?}\n"
            "裸ID快路径: 必须带版本锁 {id: 42, at_revision: 7}，版本不符离线拒 STALE_REVISION。\n"
            "三态返回: MATCHED | AMBIGUOUS(含Top-5候选) | NOT_FOUND(含Top-3近邻)。"
        )
    if topic == "plastic_process":
        return (
            "# 塑料壳体双路线工艺铁律 (part_profile='thin_shell')\n"
            "- 路线 A (推荐, Creo 开口抽壳最稳): 主外形实心体 -> 分型拆体(split_body) -> 定向外拔模(>=1.0~1.5°) "
            "+ 外大圆角(R_out >= T+0.3mm) -> 选分型面开口抽壳(T=1.3~1.5mm) -> 止口/BOSS/筋/卡扣/插销 -> 内部小拔模与根部圆角。\n"
            "- 路线 B (封闭抽壳再拆): 主外形 -> 双向外拔模 + 外大圆角(R_out >= T+0.3mm) -> 封闭抽壳 -> 分型拆体 -> 内部特征。\n"
            "硬阻断: 抽壳前必须完成外拔模与 R_out>=T+0.3mm，严禁抽壳前打内部 BOSS/筋/卡扣/孔！\n"
            "分级豁免: solid_mechanism / wheel_revolve 豁免抽壳检查；raw 仅做语法与选择器检查。"
        )
    if topic == "tolerance_table":
        return _build_tolerance_table_text()
    if topic == "toy_macros":
        return (
            "# 6 大注塑宏速查\n"
            "- macro:boss: 自攻螺丝/定位柱，壁厚<=0.7T，顶低于分型面 0.15~0.3mm，根部 R0.3。\n"
            "- macro:snap_fit: 必填 molding_strategy='pass_through_hole'|'lifter'；穿孔出模侧壁斜度>=3~5°，ABS 应变<3.5%。\n"
            "- macro:lip_groove: 止口单边间隙 0.05~0.10mm，轴向避空 0.15~0.25mm，美工线 0.2~0.3mm。\n"
            "- macro:rib_network: 筋厚 0.5~0.6T，顶厚>=0.4mm，H<=3T，双侧拔模>=0.5~1.0°。\n"
            "- macro:pin_hole_pair / macro:mating_half: 压筋紧配 3~4 条 0.10~0.15mm 压筋 + 底隙 0.3~0.5mm。\n"
            "- macro:hinge_joint: 活动间隙 +0.08~0.12mm，轴向 +0.10~0.15mm + 物理限位挡块。\n"
            "传 op_name 可看具体 YAML 范例。"
        )
    if topic == "error_recovery":
        return (
            "# 11 个规范错误码与恢复指南\n"
            "- VALIDATION_ERROR: 参数/工艺/同名覆盖/幂等异体/未核销尺寸硬阻断 -> 按 fix_hint 修正。\n"
            "- STALE_REVISION / BASELINE_DRIFT: 先 creo_inspect(summary) 刷版本号后重试。\n"
            "- SELECTOR_AMBIGUOUS / SELECTOR_NOT_FOUND: 按 candidates 补充 point/bbox/normal。\n"
            "- REGEN_FAILED / ASSERTION_FAILED: 已自动回滚(rollback.succeeded=true)，修改参数重试。\n"
            "- TOOLKIT_BUSY / DAEMON_UNAVAILABLE: 稍等或 creo_session(restart_daemon)。\n"
            "- CAPABILITY_UNAVAILABLE: 缺 GUI/许可/可选依赖，按 fix_hint 补装或降级。\n"
            "- UNKNOWN_OUTCOME: 写锁已激活！严禁盲目重写，先 creo_recover(inspect_lock) 再 reconcile_rollback 或 reconcile_accept。"
        )
    if topic == "sop":
        return (
            "# CAD 零基础 5 步玩具逆向实战 SOP\n"
            "Step 1 拆机视频(2min 1080p, 铺1cm网格垫板, 圆孔一律报直径Ø, 液晶屏朝镜头停1s) + 10s 长焦(>=40cm 2x/3x)环拍 "
            "-> creo_reverse(video_ingest) 建初始骨架并抽正交帧 -> 1 分钟核销《复核清单》由 caliper_blueprint 升格 L1_HARD。\n"
            "Step 2 冻结 .creo_v2/skeleton.yaml（1:1 成品名义尺寸 + mating_pairs + 全部 L1_HARD）。\n"
            "Step 3 走塑料壳体路线 A 建对称/配对壳坯 -> creo_render(six_views|compare) 对照实物微调。\n"
            "Step 4 加 BOSS/止口/压筋插销/穿孔卡扣/关节 -> creo_render(section) 看真 3D 剖面 + 装配干涉检查。\n"
            "Step 5 导 SLA STL 手板试装 -> 如有松紧偏差走 fit_feedback 反调 -> DFM 全绿后 creo_export(factory_package) 开模！"
        )
    if topic == "astra_prompt":
        return (
            "# 拆机视频结构化逆向提取 Prompt（可直接粘贴至多模态网页端，结果再贴回 creo_reverse(mode='video_ingest', inputs={backend:'paste', raw_payload:...})）\n"
            "你是资深塑料玩具模具逆向工程师。请观看拆机视频并听写全部口述卡尺读数，**仅输出单个严格合法的 JSON 代码块**（禁止多余字段）：\n"
            "1. `parts`: [{part_id(仅ASCII字母数字下划线<=31字), display_name, quantity, material(ABS|POM|PP|PVC|PC), "
            "surface_finish(polish|spark_erode|texture_fine|texture_heavy), part_profile(thin_shell|solid_mechanism|wheel_revolve|raw), "
            "symmetry_pair_of?, asymmetry_notes?, bbox_mm:[X,Y,Z]?, nominal_wall_mm?}]\n"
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
    """Return concise guide markdown for a topic, optionally narrowed to one op_name."""
    if topic not in GUIDE_TOPICS:
        raise CreoV2Error(
            ErrorCode.VALIDATION_ERROR,
            f"Unknown guide topic '{topic}'. Allowed: {', '.join(GUIDE_TOPICS)}.",
            stage="guide",
        )
    if op_name:
        key = op_name.strip()
        if key in _OP_EXAMPLES:
            return f"# Example: {key}\n```yaml\n{_OP_EXAMPLES[key]}\n```"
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
