"""Recipe 目录(v0 概念落地)— 内置模型 recipe 快照 + 按集群真实显存过滤。

数据形状对齐 vllm-project/recipes(结构化 YAML → 静态 JSON,Apache-2.0)与
SGLang cookbook:一条 recipe = 模型 × 变体(精度/显存)× 引擎 serve 参数。
VRAM 沿用 recipes 仓库公式 params × bytes × 1.2(bf16=2 / fp8=1 / int4=0.5),
条目值是演示用近似;后续可替换为从 recipes JSON 拉取 + 缓存(接口不变)。

过滤只信 gpu_prober 的真实占用(``state=='free'`` 的卡才算可用容量),只做
UI 置灰,不碰调度;提交仍是"模板令牌替换 → POST /api/v1/jobs",与训练 /
notebook 同一条代码路径。三档判定:
- 绿「可部署」:有变体 + TP 在空闲卡上装得下;
- 琥珀「卡忙 · 需排队」:空闲装不下,但按整卡容量装得下(排队等卡空);
- 红「装不下」:整卡容量也装不下最小变体。
"""
from __future__ import annotations

from dataclasses import dataclass

from src.console.gpu_prober import STORE
from src.console.template_store import Template

RESERVE_GB = 0.4  # 每卡给 runtime/KV cache 之外的余量
VLLM_IMAGE = "vllm/vllm-openai:v0.18.0"
SGLANG_IMAGE = "lmsysorg/sglang:latest"


@dataclass(frozen=True)
class Variant:
    id: str
    label: str
    gb: float             # vram_minimum_gb(params × bytes × 1.2)
    quant_flag: str = ""  # vllm 的量化 flag(INT4 等需要显式传)


@dataclass(frozen=True)
class Recipe:
    id: str               # HF 风格 org/model
    slug: str             # URL 用(无斜杠)
    name: str
    provider: str
    params: str
    arch: str
    ctx: str
    engines: tuple = ("vllm", "sglang")
    variants: tuple = ()


RECIPES: list[Recipe] = [
    Recipe(id="inclusionAI/Ling-3.0-tiny", slug="ling-3-0-tiny", name="Ling-3.0-tiny",
           provider="inclusionAI", params="7.9B/1.3B", arch="MoE", ctx="131K",
           variants=(Variant("bf16", "BF16", 19.0),
                     Variant("fp8", "FP8", 9.5),
                     Variant("int4", "INT4", 4.8, "--quantization=int4"))),
    Recipe(id="openai/gpt-oss-20b", slug="gpt-oss-20b", name="gpt-oss-20b",
           provider="OpenAI", params="21B", arch="dense", ctx="131K",
           variants=(Variant("mxfp4", "MXFP4", 12.6),)),
    Recipe(id="Qwen/Qwen3-8B", slug="qwen3-8b", name="Qwen3-8B",
           provider="Qwen", params="8B", arch="dense", ctx="131K",
           variants=(Variant("bf16", "BF16", 19.2),
                     Variant("int4", "INT4", 4.8, "--quantization=int4"))),
    Recipe(id="Qwen/Qwen3-30B-A3B", slug="qwen3-30b-a3b", name="Qwen3-30B-A3B",
           provider="Qwen", params="30B/3B", arch="MoE", ctx="131K",
           variants=(Variant("bf16", "BF16", 72.0),
                     Variant("fp8", "FP8", 36.0),
                     Variant("int4", "INT4", 18.0, "--quantization=int4"))),
    Recipe(id="Z-Image/Z-Image-Turbo", slug="z-image-turbo", name="Z-Image-Turbo",
           provider="Z-Image", params="6B", arch="diffusion", ctx="—",
           engines=("sglang",),
           variants=(Variant("bf16", "BF16", 14.4),
                     Variant("fp8", "FP8", 7.2))),
    Recipe(id="zai-org/GLM-5.3-Flash", slug="glm-5-3-flash", name="GLM-5.3-Flash",
           provider="zai-org", params="321B/18B", arch="MoE", ctx="1M",
           variants=(Variant("fp8", "FP8", 385.0),
                     Variant("int4", "INT4", 193.0, "--quantization=int4"))),
    Recipe(id="deepseek-ai/DeepSeek-V4-Flash", slug="deepseek-v4-flash", name="DeepSeek-V4-Flash",
           provider="deepseek-ai", params="285B/13B", arch="MoE", ctx="1M",
           variants=(Variant("fp8", "FP8", 342.0),
                     Variant("int4", "INT4", 171.0, "--quantization=int4"))),
    Recipe(id="zai-org/GLM-5.3", slug="glm-5-3", name="GLM-5.3",
           provider="zai-org", params="743B/39B", arch="MoE", ctx="1M",
           variants=(Variant("fp8", "FP8", 892.0),)),
    Recipe(id="tencent/Hunyuan-Hy4", slug="hunyuan-hy4", name="Hunyuan Hy4-preview",
           provider="tencent", params="770B/49B", arch="MoE", ctx="1M",
           variants=(Variant("bf16", "BF16", 1848.0),
                     Variant("fp8", "FP8", 924.0))),
]

_BY_SLUG = {r.slug: r for r in RECIPES}


def get(slug: str) -> Recipe | None:
    return _BY_SLUG.get(slug)


# ── 容量与匹配(只信 prober 真实数据) ─────────────────────────────────────

def _caps(only_free: bool) -> list[tuple[str, str, list[float]]]:
    """[(node, gpu_name, [每卡空闲 GB 降序])];only_free=False 时按整卡容量算。"""
    out: list[tuple[str, str, list[float]]] = []
    for node, data in STORE.snapshot().items():
        caps: list[float] = []
        name = ""
        for g in data.get("gpus") or []:
            if only_free and getattr(g, "state", "free") != "free":
                continue
            caps.append(max(0.0, (g.mem_total_mb - (g.mem_used_mb if only_free else 0)) / 1024.0))
            name = g.name
        if caps:
            out.append((node, name, sorted(caps, reverse=True)))
    return out


def _fit(v: Variant, only_free: bool) -> tuple[int, float, str, str] | None:
    """给定变体找最小可行 TP;返回 (tp, need_gb, node, gpu_name) 或 None。"""
    for node, gname, caps in _caps(only_free):
        for tp in range(1, len(caps) + 1):
            need = v.gb / tp
            if need <= caps[tp - 1] - RESERVE_GB:  # caps 降序,第 tp 张即最紧的一张
                return tp, need, node, gname
    return None


def _best(r: Recipe, only_free: bool) -> tuple[Variant, int, float, str, str] | None:
    for v in r.variants:  # 列表序即质量序,先高精度
        hit = _fit(v, only_free)
        if hit:
            tp, need, node, gname = hit
            return v, tp, need, node, gname
    return None


# ── 视图 ────────────────────────────────────────────────────────────────────

def launch_view(r: Recipe, prefer: str | None) -> dict:
    """启动页上下文:选定变体(active)+ 全变体药丸 + 判定说明 + 生成 Template。"""
    chosen = next((v for v in r.variants if v.id == prefer), None)
    hit_free = _fit(chosen, True) if chosen else None
    if chosen is None or (hit_free is None and prefer is None):
        best = _best(r, True) or _best(r, False)
        chosen = best[0] if best else r.variants[0]
    hit = _fit(chosen, True) or _fit(chosen, False)
    tp = hit[0] if hit else 1
    pills = [{
        "id": v.id, "label": v.label, "gb": v.gb,
        "active": v.id == chosen.id,
        "fit": _fit(v, True) is not None,
        "url": f"/quickstart/recipe/{r.slug}?variant={v.id}",
    } for v in r.variants]
    if hit:
        _, need, node, gname = hit
        note = {"ok": True,
                "text": f"{chosen.gb:.1f}GB ÷ TP{tp} = {need:.1f}GB/卡 ≤ 空闲容量({gname} @ {node})"}
    else:
        biggest = max((caps[0] for _, _, caps in _caps(False)), default=0.0)
        note = {"ok": False,
                "text": f"装不下:需 {chosen.gb:.1f}GB/卡 > 最大卡 {biggest:.0f}GB(仅供查看,提交前请换变体)"}
    return {
        "slug": r.slug, "name": r.name, "id": r.id, "provider": r.provider,
        "engine": r.engines[0], "pills": pills, "note": note,
        "tpl": to_template(r, chosen, tp),
    }


def _cmd_line(r: Recipe, v: Variant, tp: int) -> str:
    """单条 serve 命令预览(部署页展示用;与 to_template 的 command 同源)。"""
    if r.engines[0] == "sglang":
        parts = ["python3 -m sglang.launch_server", f"--model-path={r.id}",
                 f"--tp={tp}", "--host=0.0.0.0", "--port=8000"]
    else:
        parts = ["python3 -m vllm.entrypoints.openai.api_server", f"--model={r.id}",
                 "--host=0.0.0.0", "--port=8000"]
        if tp > 1:
            parts.append(f"--tensor-parallel-size={tp}")
        if v.quant_flag:
            parts.append(v.quant_flag)
    return " \\\n  ".join(parts)


def deploy_view() -> dict:
    """发布推理独立页(/deploy)的完整上下文:GPU 概览 + 全量 recipe(含每变体
    判定与命令预览)。JSON 可序列化,页面用 Alpine 驱动选择交互。"""
    snapshot = STORE.snapshot()
    gpus = []
    for node, data in snapshot.items():
        for g in data.get("gpus") or []:
            total = g.mem_total_mb / 1024.0
            used = g.mem_used_mb / 1024.0
            gpus.append({"node": node, "name": g.name, "state": g.state,
                         "used": round(used, 1), "total": round(total, 1),
                         "free": round(max(0.0, total - used), 1)})
    entries = []
    for r in RECIPES:
        hit = _best(r, True)
        total_fit = _best(r, False)
        variants = []
        for v in r.variants:
            f = _fit(v, True)
            variants.append({"id": v.id, "label": v.label, "gb": v.gb,
                             "fit": f is not None, "tp": f[0] if f else None,
                             "cmd": _cmd_line(r, v, f[0] if f else 1)})
        if hit:
            v, tp = hit[0], hit[1]
            badge = {"cls": "ok",
                     "text": f"可部署 · {v.label}" + (f" · TP{tp}" if tp > 1 else "")}
        elif total_fit:
            v, tp, need = total_fit[0], total_fit[1], total_fit[2]
            badge = {"cls": "wait",
                     "text": f"卡忙 · 需排队({v.label} 需 {need:.1f}GB/卡)"}
        else:
            biggest = max((caps[0] for _, _, caps in _caps(False)), default=0.0)
            badge = {"cls": "no",
                     "text": f"装不下 · 最小需 {r.variants[-1].gb:.1f}GB(最大卡 {biggest:.0f}GB)"}
        entries.append({
            "slug": r.slug, "name": r.name, "provider": r.provider,
            "params": r.params, "arch": r.arch, "ctx": r.ctx,
            "engines": "+".join(r.engines),
            "variants": variants, "badge": badge,
            "launch": f"/quickstart/recipe/{r.slug}?variant={(hit or total_fit)[0].id}"
                      if (hit or total_fit) else None,
            "deployable": badge["cls"] != "no",
        })
    return {"gpus": gpus, "entries": entries, "unknown": not snapshot}


def to_template(r: Recipe, v: Variant, tp: int) -> Template:
    """recipe → inference 模板(与内置 vLLM 模板同一 YAML 形状,过同一校验)。"""
    engine = r.engines[0]
    if engine == "sglang":
        image = SGLANG_IMAGE
        command = ["python3", "-m", "sglang.launch_server",
                   f"--model-path={r.id}", f"--tp={tp}", "--host=0.0.0.0", "--port=8000"]
    else:
        image = VLLM_IMAGE
        command = ["python3", "-m", "vllm.entrypoints.openai.api_server",
                   f"--model={r.id}", "--host=0.0.0.0", "--port=8000"]
        if tp > 1:
            command.append(f"--tensor-parallel-size={tp}")
        if v.quant_flag:
            command.append(v.quant_flag)
    cmd_lines = "\n".join(f"      - {c}" for c in command)
    yaml_text = f"""kind: inference
version: v0.1
job:
  name: __NAME__
  namespace: __NAMESPACE__
  priority: medium
  description: "{r.name}({v.label})serving · recipe {r.id}"
environment:
  image: __IMAGE__
  command:
{cmd_lines}
service:
  replicas: 1
  port: 8000
  healthCheck: /health
  startupTimeout: 15m
resources:
  pool: __POOL__
  gpu: __GPU__
  cpu: __CPU__
  memory: __MEMORY__
storage:
  workdirs:
    - path: /workspace/models
"""
    return Template(
        name=f"recipe-{r.slug}-{v.id}", display=f"{r.name} · {v.label}",
        description=f"{r.provider} · {r.params} · {r.arch} · {r.ctx} ctx(Recipe 目录)",
        kind="inference", tags=("Recipe", r.provider, v.label),
        builtin=True, gpu=tp, cpu=8, memory="16Gi", image=image, yaml=yaml_text,
    )
