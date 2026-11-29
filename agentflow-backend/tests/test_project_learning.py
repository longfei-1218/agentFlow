"""项目学习 Agent 的三个内置工具。"""
import importlib.util
from pathlib import Path

from app.resources import catalog
from app.services.tool_runner import normalize_args

TOOLS_ROOT = Path(__file__).resolve().parents[1] / "resources" / "builtin_tools"


def load_tool(name: str):
    catalog.clear_cache()
    package_dir = TOOLS_ROOT / name
    spec = importlib.util.spec_from_file_location(f"test_{name}", package_dir / "tool.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_search_interview_experiences_parses_nowcoder_and_xiaohongshu(monkeypatch):
    module = load_tool("search_interview_experiences")
    nowcoder_html = """
    <a href="/discuss/123?sourceSSR=search" target="_blank" class="tw-cursor-pointer po">
      字节跳动 前端开发 面经
    </a>
    <div id="feed-post-content-123">
      <div class="placeholder-text">面经 一面：React Fiber 渲染流程、项目难点怎么讲？</div>
    </div>
    """
    xhs_html = """
    <ul>
      <li class="res-list">
        <h3><a data-mdurl="https://www.xiaohongshu.com/explore/abc">前端面经：项目怎么讲才有亮点</a></h3>
        <p><span data-result-summary">面试官追问项目取舍和性能指标。</span></p>
      </li>
    </ul>
    """

    def fake_fetch(url: str) -> str:
        return nowcoder_html if "nowcoder.com" in url else xhs_html

    monkeypatch.setattr(module, "_fetch", fake_fetch)
    result = module.run(
        {"role": "前端开发", "company": "字节跳动", "technologies": ["React"], "limit": 3},
        {},
    )
    assert result["ok"] is True
    assert result["resultCount"] == 2
    assert result["results"][0]["platform"] == "nowcoder"
    assert result["results"][0]["url"].startswith("https://www.nowcoder.com/discuss/")
    assert "React Fiber" in result["results"][0]["snippet"]
    assert result["results"][1]["platform"] == "xiaohongshu"
    assert result["results"][1]["url"].startswith("https://www.xiaohongshu.com/")
    assert "usageNote" in result


def test_search_interview_experiences_rejects_unrelated_xhs(monkeypatch):
    module = load_tool("search_interview_experiences")
    nowcoder_html = """
    <a href="/discuss/123?sourceSSR=search" class="tw-cursor-pointer po">字节跳动 前端开发 面经</a>
    <div class="placeholder-text">一面：React 状态管理。</div>
    """
    xhs_html = """
    <li class="res-list"><h3><a data-mdurl="https://www.xiaohongshu.com/explore/abc">猫咪羊奶粉测评</a></h3>
    <p><span data-result-summary">宠物用品分享。</span></p></li>
    """
    monkeypatch.setattr(
        module, "_fetch", lambda url: nowcoder_html if "nowcoder.com" in url else xhs_html
    )
    result = module.run({"role": "前端开发", "company": "字节跳动", "limit": 3}, {})
    assert result["resultCount"] == 1
    assert result["results"][0]["platform"] == "nowcoder"


def test_inspect_local_project_detects_stack_and_skips_secrets(tmp_path, monkeypatch):
    module = load_tool("inspect_local_project")
    root = tmp_path / "demo"
    (root / "app").mkdir(parents=True)
    (root / "package.json").write_text(
        '{"dependencies":{"react":"18","vite":"5","typescript":"5"}}', encoding="utf-8"
    )
    (root / "requirements.txt").write_text("fastapi\nlanggraph\n", encoding="utf-8")
    (root / "README.md").write_text("# Demo\nA learning project.\n", encoding="utf-8")
    (root / "app" / "main.py").write_text("from fastapi import FastAPI\n", encoding="utf-8")
    (root / ".env").write_text("SECRET=do-not-read", encoding="utf-8")
    monkeypatch.setenv("AGENTFLOW_PROJECT_ROOTS", str(tmp_path))

    result = module.run({"path": str(root), "focus": ["React", "FastAPI"], "max_files": 6}, {})
    assert result["ok"] is True
    assert "React" in result["detectedStack"]
    assert "FastAPI" in result["detectedStack"]
    paths = [item["path"] for item in result["files"]]
    assert "README.md" in paths
    assert "app/main.py" in paths
    assert ".env" not in paths
    assert all("SECRET" not in item["content"] for item in result["files"])


def test_inspect_local_project_rejects_outside_path(tmp_path, monkeypatch):
    module = load_tool("inspect_local_project")
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    monkeypatch.setenv("AGENTFLOW_PROJECT_ROOTS", str(allowed))
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        module.run({"path": str(outside)}, {})
    except module.ProjectError as exc:
        assert exc.code == "PROJECT_PATH_FORBIDDEN"
    else:  # pragma: no cover
        raise AssertionError("应拒绝授权目录之外的路径")


def test_render_learning_report_escapes_and_writes_html(tmp_path):
    module = load_tool("render_learning_report")
    result = module.run(
        {
            "title": "AgentFlow 学习诊断",
            "matchScore": 82,
            "target": {
                "technology": "Agent",
                "role": "AI Agent 开发",
                "level": "L3 精通",
                "maturity": "能独立排障",
                "interviewFocus": ["工具调用", "评测"],
            },
            "project": {
                "name": "AgentFlow",
                "source": "local",
                "sourceType": "local",
                "summary": "Agent 编排平台",
                "stack": ["React", "FastAPI"],
            },
            "interviewEvidence": [
                {
                    "platformLabel": "牛客",
                    "title": "面经 <script>alert(1)</script>",
                    "url": "https://www.nowcoder.com/discuss/1",
                    "snippet": "追问工具失败",
                    "takeaway": "要补评测",
                }
            ],
            "strengths": [
                {
                    "title": "有 trace",
                    "projectEvidence": "eval_results",
                    "interviewSignal": "故障定位",
                    "talkingPoint": "讲节点粒度",
                }
            ],
            "gaps": [
                {
                    "title": "缺真实 Flow 样本",
                    "severity": "high",
                    "current": "只有单测",
                    "target": "3 条真实评测",
                    "actions": ["构造 Flow", "跑评测"],
                }
            ],
            "knowledge": [
                {
                    "module": "可观测性",
                    "priority": "P0",
                    "why": "面试会追问",
                    "mustMaster": ["trace", "归因"],
                    "practice": "画一条失败时间线",
                    "resources": [{"title": "OpenTelemetry", "url": "https://opentelemetry.io/", "type": "docs"}],
                }
            ],
            "learningPath": [
                {"phase": "第一阶段", "weeks": "第 1 周", "goal": "补齐证据", "tasks": ["跑 Flow"], "output": "评测报告"}
            ],
            "interviewDrill": [
                {"question": "怎么定位失败节点？", "answerFramework": "分类→重试→trace→指标"}
            ],
            "metadata": {"confidence": "中", "limitations": ["面经是摘要"]},
        },
        {"artifact_dir": str(tmp_path / "artifacts")},
    )
    assert result["ok"] is True
    assert result["format"] == "html"
    assert result["downloadUrl"].startswith("/api/artifacts/")
    html = Path(result["path"]).read_text(encoding="utf-8")
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    for section in ("目标画像", "项目全景", "面经证据", "项目亮点", "缺失项", "需要补充掌握的知识", "学习路径", "面试追问演练", "证据与限制"):
        assert section in html
    assert "82" in html
    assert "overflow-wrap: anywhere" in html


def test_normalize_args_unwraps_nested_model_arguments():
    nested = {"target": {"role": "AI Agent"}, "project": {"name": "AgentFlow"}}
    assert normalize_args({"arguments": nested}) == nested
    assert normalize_args({"arguments": '{"target":{"role":"AI Agent"}}'}) == {
        "target": {"role": "AI Agent"}
    }
    assert normalize_args({"target": {"role": "AI Agent"}, "extra": 1}) == {
        "target": {"role": "AI Agent"},
        "extra": 1,
    }
    assert normalize_args(None) == {}


def test_inspect_local_project_prioritizes_exact_focus_file():
    module = load_tool("inspect_local_project")
    tree = [
        {"path": "README.md", "size": 100},
        {"path": "app/main.py", "size": 100},
        {"path": "app/services/eval_engine.py", "size": 100},
        {"path": "app/services/tool_runner.py", "size": 100},
    ]
    selected = module._related_files(tree, ["eval_engine"], 2)
    assert selected[0]["path"] == "app/services/eval_engine.py"
