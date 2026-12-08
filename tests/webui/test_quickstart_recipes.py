"""发布推理(/deploy)与 recipe 启动的渲染与判定测试。

不连集群:STORE.snapshot 打桩,验证
- /deploy 独立页渲染(GPU 概览 + 目录 + 三档徽标数据);
- /quickstart 回归纯模板陈列馆(不再内嵌 Recipe 区块);
- /quickstart/recipe/{slug} 启动页(变体条 + 同一提交路径的模板);
- 生成的 YAML 过 validate_template_yaml(kind=inference),与本地模板同契约。
"""
from types import SimpleNamespace as NS

import json

import pytest

from src.console import recipe_source


def esc(s: str) -> str:
    """徽标等文案经 tojson 嵌入 HTML 时被转成 \\uXXXX,断言要找转义形式。"""
    return json.dumps(s)[1:-1]


def _gpu(state: str, used_mb: float) -> NS:
    return NS(index=0, uuid="GPU-x", name="RTX 5060 Ti", util=0.0,
              mem_used_mb=used_mb, mem_total_mb=16311.0, state=state, processes=[])


@pytest.fixture
def fake_store(monkeypatch):
    def set_(gpus):
        monkeypatch.setattr(recipe_source.STORE, "snapshot",
                            lambda: {"runw": {"gpus": gpus}})
    return set_


@pytest.mark.asyncio
async def test_deploy_page_renders_with_wait_and_no_fit(client, fake_store):
    fake_store([_gpu("busy", 12132.0)])  # 卡被占满,无空闲
    r = await client.get("/deploy", headers={"Accept": "text/html"})
    assert r.status_code == 200
    assert "发布推理" in r.text
    assert "VRAM = params" in r.text      # 公式说明存在
    assert esc("需排队") in r.text          # 卡忙档:空闲 0 但整卡装得下
    assert esc("装不下 · 最小需") in r.text  # 16G 卡装不下的档
    # GPU 概览条展示真实卡
    assert "RTX 5060 Ti" in r.text
    assert "占用" in r.text


@pytest.mark.asyncio
async def test_deploy_page_green_when_free(client, fake_store):
    fake_store([_gpu("free", 2100.0)])
    r = await client.get("/deploy", headers={"Accept": "text/html"})
    assert r.status_code == 200
    assert esc("可部署") in r.text           # 徽标(嵌入 JSON 的转义形式)
    assert "空闲" in r.text                   # GPU 概览条(服务端渲染)
    # 每个条目带变体命令预览与启动链接
    assert "vllm.entrypoints.openai.api_server" in r.text
    assert "/quickstart/recipe/ling-3-0-tiny" in r.text


@pytest.mark.asyncio
async def test_deploy_page_unknown_gpu_state(client, monkeypatch):
    monkeypatch.setattr(recipe_source.STORE, "snapshot", lambda: {})
    r = await client.get("/deploy", headers={"Accept": "text/html"})
    assert r.status_code == 200
    assert "暂无 GPU 采集数据" in r.text


@pytest.mark.asyncio
async def test_quickstart_no_longer_embeds_recipe_section(client, fake_store):
    fake_store([_gpu("free", 2100.0)])
    r = await client.get("/quickstart", headers={"Accept": "text/html"})
    assert r.status_code == 200
    assert "Recipe 目录" not in r.text   # 回归纯模板陈列馆


@pytest.mark.asyncio
async def test_recipe_launch_page_renders_variant_bar(client, fake_store):
    fake_store([_gpu("free", 2100.0)])
    r = await client.get("/quickstart/recipe/ling-3-0-tiny",
                         headers={"Accept": "text/html"})
    assert r.status_code == 200
    assert "Recipe 变体" in r.text
    assert "从模板启动" in r.text               # 与本地模板同一启动页
    assert "指定数量" in r.text                 # 同一套 GPU 分配表单
    assert "vllm.entrypoints.openai.api_server" in r.text
    r2 = await client.get("/quickstart/recipe/ling-3-0-tiny?variant=int4",
                          headers={"Accept": "text/html"})
    assert "INT4" in r2.text


@pytest.mark.asyncio
async def test_recipe_unknown_slug_redirects(client):
    r = await client.get("/quickstart/recipe/no-such-model")
    assert r.status_code == 302


def test_generated_yaml_passes_gpuctl_validation():
    from src.console.template_store import validate_template_yaml
    for rec in recipe_source.RECIPES:
        v = recipe_source.launch_view(rec, None)
        kind = validate_template_yaml(v["tpl"].yaml)
        assert kind == "inference", rec.id


def test_deploy_view_shape():
    recipe_source.STORE.snapshot = lambda: {}
    view = recipe_source.deploy_view()
    assert view["unknown"] is True
    assert len(view["entries"]) == len(recipe_source.RECIPES)
    for e in view["entries"]:
        assert {"slug", "name", "provider", "variants", "badge", "launch"} <= set(e)
        for v in e["variants"]:
            assert {"id", "label", "gb", "fit", "tp", "cmd"} <= set(v)
