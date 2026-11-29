"""把项目学习诊断渲染成固定模板 HTML 并落盘。

模型只提供结构化字段，模板、转义、布局和打印样式由代码控制；
不接受模型传入原始 HTML，避免报告里出现未转义内容。
"""
from __future__ import annotations

import html
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

_MAX_TEXT = 6000


class ReportError(RuntimeError):
    def __init__(self, message: str, code: str = "LEARNING_REPORT_FAILED") -> None:
        super().__init__(message)
        self.code = code


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return str(value)
    return str(value).strip()


def _clip(value: str, limit: int = _MAX_TEXT) -> str:
    value = value.strip()
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def _esc(value: Any) -> str:
    return html.escape(_clip(_text(value)), quote=False)


def _list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [_clip(_text(item), 1200) for item in value if _text(item)]


def _items(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _url(value: Any) -> str:
    raw = _text(value)
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    return html.escape(raw, quote=True)


def _link(value: Any, label: str) -> str:
    url = _url(value)
    if not url:
        return f"<span>{_esc(label)}</span>"
    return f'<a href="{url}" target="_blank" rel="noopener noreferrer">{_esc(label)}</a>'


def _chips(values: Any, cls: str = "chip") -> str:
    return "".join(f'<span class="{cls}">{_esc(item)}</span>' for item in _list(values))


def _severity(value: Any) -> tuple[str, str]:
    raw = _text(value).lower()
    if raw in {"high", "严重", "高"} or "高" in raw:
        return "high", "高优先级"
    if raw in {"low", "低"} or "低" in raw:
        return "low", "低优先级"
    return "medium", "中优先级"


def _section(section_id: str, number: str, title: str, subtitle: str, body: str) -> str:
    return f"""
    <section class="section" id="{section_id}">
      <div class="section-head">
        <span class="section-no">{_esc(number)}</span>
        <div>
          <h2>{_esc(title)}</h2>
          {f'<p class="section-sub">{_esc(subtitle)}</p>' if subtitle else ''}
        </div>
      </div>
      {body}
    </section>"""


def _empty(text: str) -> str:
    return f'<div class="empty">{_esc(text)}</div>'


def _target_section(target: dict[str, Any]) -> str:
    technology = _text(target.get("technology"))
    role = _text(target.get("role"))
    level = _text(target.get("level"))
    maturity = _text(target.get("maturity"))
    horizon = _text(target.get("horizon"))
    focus = _list(target.get("interviewFocus"))
    summary = _text(target.get("summary"))
    rows = [
        ("目标技术", technology or "未明确"),
        ("目标岗位", role or "未明确"),
        ("成熟度等级", level or "未明确"),
        ("能力目标", maturity or "未明确"),
        ("时间窗口", horizon or "未明确"),
    ]
    body = '<div class="target-grid">'
    for label, value in rows:
        body += f'<div class="target-cell"><span>{_esc(label)}</span><strong>{_esc(value)}</strong></div>'
    body += "</div>"
    if summary:
        body += f'<p class="lead">{_esc(summary)}</p>'
    if focus:
        body += f'<div class="chip-row"><span class="chip-label">面试考察焦点</span>{_chips(focus, "chip accent")}</div>'
    return _section("target", "01", "目标画像", "先把“学什么、学到什么程度、为了什么面试”钉死", body)


def _project_section(project: dict[str, Any]) -> str:
    name = _text(project.get("name")) or "用户项目"
    source = _text(project.get("source"))
    source_type = _text(project.get("sourceType"))
    summary = _text(project.get("summary"))
    my_role = _text(project.get("myRole"))
    scale = _text(project.get("scale"))
    stack = _list(project.get("stack"))
    links = _items(project.get("links"))
    body = f"""
    <div class="project-hero">
      <div>
        <div class="project-kicker">{_esc(source_type or "项目载体")}</div>
        <h3>{_esc(name)}</h3>
        {f'<p>{_esc(summary)}</p>' if summary else ''}
      </div>
      <div class="project-meta">
        <div><span>我的角色</span><strong>{_esc(my_role or "待补充")}</strong></div>
        <div><span>项目规模</span><strong>{_esc(scale or "待补充")}</strong></div>
      </div>
    </div>"""
    if stack:
        body += f'<div class="chip-row"><span class="chip-label">技术栈</span>{_chips(stack)}</div>'
    if links:
        body += '<div class="link-row">'
        for item in links:
            body += _link(item.get("url"), _text(item.get("label")) or "项目入口") + " "
        body += "</div>"
    if source:
        body += f'<p class="source-line">证据来源：{_esc(source)}</p>'
    return _section("project", "02", "项目全景", "把项目讲到能经受追问，而不是只罗列技术名词", body)


def _evidence_section(evidence: list[dict[str, Any]]) -> str:
    if not evidence:
        body = _empty("还没有拿到公开面经证据。报告中的面试判断只能标为推测。")
    else:
        body = '<div class="evidence-grid">'
        for index, item in enumerate(evidence, 1):
            platform = _text(item.get("platformLabel") or item.get("platform"))
            title = _text(item.get("title")) or f"面经线索 {index}"
            snippet = _text(item.get("snippet"))
            takeaway = _text(item.get("takeaway"))
            questions = _list(item.get("questions"))
            tags = _list(item.get("focusTags"))
            body += '<article class="evidence-card">'
            body += f'<div class="evidence-top"><span class="platform">{_esc(platform or "公开来源")}</span><span class="evidence-index">E{index:02d}</span></div>'
            body += f'<h3>{_link(item.get("url"), title)}</h3>'
            if snippet:
                body += f'<p class="snippet">{_esc(snippet)}</p>'
            if takeaway:
                body += f'<p class="takeaway"><b>对项目的含义：</b>{_esc(takeaway)}</p>'
            if questions:
                body += '<div class="mini-list"><b>高频追问</b><ul>'
                body += "".join(f"<li>{_esc(question)}</li>" for question in questions[:8])
                body += "</ul></div>"
            if tags:
                body += f'<div class="chip-row tight">{_chips(tags, "chip small")}</div>'
            body += "</article>"
        body += "</div>"
    return _section("evidence", "03", "面经证据", "只把搜索页公开摘要当作线索，不把摘要扩写成面试原文", body)


def _strengths_section(items: list[dict[str, Any]]) -> str:
    if not items:
        body = _empty("没有提炼出可靠的项目亮点，先补充真实实现与可量化结果。")
    else:
        body = '<div class="card-grid two">'
        for index, item in enumerate(items, 1):
            title = _text(item.get("title")) or f"亮点 {index}"
            evidence = _text(item.get("projectEvidence")) or _text(item.get("evidence"))
            signal = _text(item.get("interviewSignal"))
            talking = _text(item.get("talkingPoint"))
            body += f"""
            <article class="insight-card strength">
              <div class="card-index">S{index:02d}</div>
              <h3>{_esc(title)}</h3>
              {f'<p><b>项目证据：</b>{_esc(evidence)}</p>' if evidence else ''}
              {f'<p><b>面经对应：</b>{_esc(signal)}</p>' if signal else ''}
              {f'<p class="quote"><b>面试怎么讲：</b>{_esc(talking)}</p>' if talking else ''}
            </article>"""
        body += "</div>"
    return _section("strengths", "04", "项目亮点", "每个亮点都必须同时有项目证据和面试价值", body)


def _gaps_section(items: list[dict[str, Any]]) -> str:
    if not items:
        body = _empty("没有识别出明显缺口，但仍需用真实追问验证。")
    else:
        body = '<div class="gap-list">'
        for index, item in enumerate(items, 1):
            severity, severity_label = _severity(item.get("severity"))
            title = _text(item.get("title")) or f"缺口 {index}"
            current = _text(item.get("current"))
            target = _text(item.get("target"))
            impact = _text(item.get("impact"))
            related = _text(item.get("relatedQuestion"))
            actions = _list(item.get("actions"))
            body += f"""
            <article class="gap-card">
              <div class="gap-head">
                <span class="severity {severity}">{_esc(severity_label)}</span>
                <h3>{_esc(title)}</h3>
              </div>
              <div class="gap-compare">
                <div><span>现状</span><p>{_esc(current or "未说明")}</p></div>
                <div><span>目标</span><p>{_esc(target or "未说明")}</p></div>
              </div>
              {f'<p><b>为什么会被追问：</b>{_esc(impact)}</p>' if impact else ''}
              {f'<p class="quote"><b>可能追问：</b>{_esc(related)}</p>' if related else ''}
              {f'<div class="action-block"><b>补齐动作</b><ol>' + ''.join(f'<li>{_esc(action)}</li>' for action in actions[:8]) + '</ol></div>' if actions else ''}
            </article>"""
        body += "</div>"
    return _section("gaps", "05", "缺失项与风险", "缺口要能落到具体代码、指标或表达上，不能只说“基础不牢”", body)


def _knowledge_section(items: list[dict[str, Any]]) -> str:
    if not items:
        return _section("knowledge", "06", "需要补充掌握的知识", "按面试权重排序，不做无限长的八股清单", _empty("尚未形成知识补齐清单。"))
    body = '<div class="knowledge-list">'
    for index, item in enumerate(items, 1):
        module = _text(item.get("module")) or f"知识模块 {index}"
        priority = _text(item.get("priority")) or "P2"
        why = _text(item.get("why"))
        must = _list(item.get("mustMaster"))
        practice = _text(item.get("practice"))
        hours = item.get("hours")
        resources = _items(item.get("resources"))
        body += f"""
        <article class="knowledge-card">
          <div class="knowledge-head"><span class="priority">{_esc(priority)}</span><h3>{_esc(module)}</h3>{f'<span class="hours">{_esc(hours)}h</span>' if hours else ''}</div>
          {f'<p><b>为什么现在学：</b>{_esc(why)}</p>' if why else ''}
          {f'<div class="two-col"><div><b>必须掌握</b><ul>' + ''.join(f'<li>{_esc(point)}</li>' for point in must[:10]) + '</ul></div>' + (f'<div><b>最小练习</b><p>{_esc(practice)}</p></div>' if practice else '') + '</div>' if must or practice else ''}
        """
        if resources:
            body += '<div class="resource-list"><b>参考入口</b>'
            for resource in resources[:6]:
                label = _text(resource.get("title")) or _text(resource.get("url")) or "资料"
                body += f'<div class="resource-line">{_link(resource.get("url"), label)}<span>{_esc(resource.get("type"))}</span></div>'
            body += "</div>"
        body += "</article>"
    body += "</div>"
    return _section("knowledge", "06", "需要补充掌握的知识", "按“面试会问 + 项目要用 + 能立刻练”排序", body)


def _path_section(items: list[dict[str, Any]]) -> str:
    if not items:
        return _section("path", "07", "学习路径", "把知识补齐变成可执行的阶段任务", _empty("尚未生成学习路径。"))
    body = '<div class="timeline">'
    for index, item in enumerate(items, 1):
        phase = _text(item.get("phase")) or f"阶段 {index}"
        weeks = _text(item.get("weeks"))
        goal = _text(item.get("goal"))
        tasks = _list(item.get("tasks"))
        output = _text(item.get("output"))
        body += f"""
        <div class="timeline-item">
          <div class="timeline-dot">{index}</div>
          <div class="timeline-body">
            <div class="timeline-head"><h3>{_esc(phase)}</h3>{f'<span class="weeks">{_esc(weeks)}</span>' if weeks else ''}</div>
            {f'<p>{_esc(goal)}</p>' if goal else ''}
            {f'<ul>' + ''.join(f'<li>{_esc(task)}</li>' for task in tasks[:10]) + '</ul>' if tasks else ''}
            {f'<div class="deliverable"><b>阶段产物：</b>{_esc(output)}</div>' if output else ''}
          </div>
        </div>"""
    body += "</div>"
    return _section("path", "07", "学习路径", "按阶段交付可验证产物，而不是按章节刷课", body)


def _drill_section(items: list[dict[str, Any]]) -> str:
    if not items:
        return _section("drill", "08", "面试追问演练", "用面经追问反向检验项目理解", _empty("尚未生成追问演练。"))
    body = '<div class="drill-list">'
    for index, item in enumerate(items, 1):
        question = _text(item.get("question")) or f"追问 {index}"
        why = _text(item.get("whyAsked"))
        framework = _text(item.get("answerFramework"))
        anchor = _text(item.get("projectAnchor"))
        body += f"""
        <article class="drill-card">
          <div class="drill-q"><span>Q{index}</span><h3>{_esc(question)}</h3></div>
          {f'<p><b>为什么问：</b>{_esc(why)}</p>' if why else ''}
          {f'<p><b>回答框架：</b>{_esc(framework)}</p>' if framework else ''}
          {f'<p class="quote"><b>落到项目：</b>{_esc(anchor)}</p>' if anchor else ''}
        </article>"""
    body += "</div>"
    return _section("drill", "08", "面试追问演练", "每个回答都要能被继续追问三层", body)


def _meta_section(meta: dict[str, Any], sources: list[dict[str, Any]]) -> str:
    generated = _text(meta.get("generatedAt")) or datetime.now().strftime("%Y-%m-%d %H:%M")
    confidence = _text(meta.get("confidence"))
    limitations = _list(meta.get("limitations"))
    source_lines = ""
    for source in sources:
        label = _text(source.get("label") or source.get("title") or source.get("url"))
        source_lines += f'<div class="source-line">{_link(source.get("url"), label)}</div>'
    body = f"""
    <div class="meta-grid">
      <div><span>生成时间</span><strong>{_esc(generated)}</strong></div>
      <div><span>证据置信度</span><strong>{_esc(confidence or "未标注")}</strong></div>
    </div>
    {f'<div class="source-box"><b>可核验来源</b>{source_lines or "<p>没有附带来源链接。</p>"}</div>' if sources else ''}
    {f'<div class="limit-box"><b>方法与限制</b><ul>' + ''.join(f'<li>{_esc(item)}</li>' for item in limitations[:8]) + '</ul></div>' if limitations else ''}
    """
    return _section("meta", "09", "证据与限制", "区分“搜索摘要、项目文件、推断”三种信息", body)


CSS = """
:root {
  --ink: #17202a;
  --muted: #627080;
  --line: #dce3ea;
  --paper: #f6f8fb;
  --white: #ffffff;
  --brand: #155eef;
  --brand-soft: #eaf1ff;
  --teal: #0f766e;
  --amber: #b45309;
  --red: #b42318;
  --radius: 18px;
  --shadow: 0 14px 38px rgba(24, 39, 75, 0.08);
}
* { box-sizing: border-box; }
html { scroll-behavior: smooth; }
body {
  margin: 0; color: var(--ink); background: var(--paper);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  line-height: 1.7; -webkit-font-smoothing: antialiased;
}
a { color: var(--brand); text-decoration: none; }
a:hover { text-decoration: underline; }
p, li, td, th, strong, .evidence-card, .source-box, .limit-box, .takeaway { overflow-wrap: anywhere; word-break: break-word; }
img, table { max-width: 100%; }
.hero {
  color: #fff; padding: 64px clamp(22px, 5vw, 72px) 52px;
  background: radial-gradient(circle at 88% 16%, rgba(82, 196, 255, .38), transparent 34%),
              linear-gradient(135deg, #0f1e3d 0%, #143a72 56%, #155eef 100%);
}
.hero-inner { max-width: 1120px; margin: 0 auto; }
.eyebrow { letter-spacing: .16em; font-size: 12px; font-weight: 700; color: #9fc6ff; text-transform: uppercase; }
h1 { font-size: clamp(30px, 5vw, 54px); line-height: 1.15; margin: 14px 0 16px; letter-spacing: -.03em; }
.hero p { max-width: 780px; color: #dbe7ff; font-size: 16px; }
.hero-chips { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 24px; }
.hero-chip { border: 1px solid rgba(255,255,255,.28); background: rgba(255,255,255,.1); padding: 7px 12px; border-radius: 999px; font-size: 13px; }
.score { margin-top: 26px; display: flex; align-items: center; gap: 14px; }
.score strong { font-size: 34px; line-height: 1; }
.score span { color: #bcd2ff; font-size: 13px; }
.layout { max-width: 1180px; margin: -22px auto 60px; padding: 0 22px; position: relative; }
.sheet { background: var(--white); border-radius: 26px; box-shadow: var(--shadow); padding: 18px clamp(20px, 4vw, 52px) 40px; }
.toc { display: flex; flex-wrap: wrap; gap: 8px; padding: 14px 0 20px; border-bottom: 1px solid var(--line); position: sticky; top: 0; background: rgba(255,255,255,.92); backdrop-filter: blur(12px); z-index: 5; }
.toc a { font-size: 13px; color: var(--muted); border: 1px solid var(--line); border-radius: 999px; padding: 5px 10px; }
.toc a:hover { color: var(--brand); border-color: #b9ccff; background: var(--brand-soft); text-decoration: none; }
.section { padding: 42px 0 8px; scroll-margin-top: 58px; }
.section-head { display: flex; gap: 16px; align-items: flex-start; margin-bottom: 20px; }
.section-no { font-size: 13px; font-weight: 800; color: var(--brand); background: var(--brand-soft); border-radius: 10px; padding: 5px 9px; }
h2 { font-size: clamp(24px, 3vw, 32px); margin: 0; letter-spacing: -.02em; }
.section-sub { margin: 4px 0 0; color: var(--muted); font-size: 14px; }
h3 { margin: 0; font-size: 19px; letter-spacing: -.01em; }
.lead { color: #334155; font-size: 16px; margin-top: 18px; }
.target-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 10px; }
.target-cell { background: var(--paper); border: 1px solid var(--line); border-radius: 14px; padding: 14px 16px; }
.target-cell span { display: block; color: var(--muted); font-size: 12px; margin-bottom: 3px; }
.target-cell strong { font-size: 15px; }
.chip-row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-top: 16px; }
.chip-label { color: var(--muted); font-size: 12px; margin-right: 2px; }
.chip { display: inline-block; padding: 4px 10px; border-radius: 999px; background: #eff4f9; color: #334155; font-size: 13px; }
.chip.accent { background: var(--brand-soft); color: #1240a0; }
.chip.small { font-size: 12px; padding: 3px 8px; }
.chip-row.tight { margin-top: 12px; }
.project-hero { display: grid; grid-template-columns: 1fr 240px; gap: 24px; background: linear-gradient(135deg, #f8fbff, #edf3fb); border: 1px solid #dbe7f7; border-radius: 20px; padding: 24px; }
.project-kicker { color: var(--brand); font-size: 12px; font-weight: 700; letter-spacing: .08em; text-transform: uppercase; }
.project-hero p { color: #475569; margin-bottom: 0; }
.project-meta { display: grid; gap: 10px; align-content: start; }
.project-meta div { background: rgba(255,255,255,.75); border: 1px solid #dbe7f7; border-radius: 12px; padding: 10px 12px; }
.project-meta span { display: block; font-size: 11px; color: var(--muted); }
.project-meta strong { font-size: 14px; }
.source-line { color: var(--muted); font-size: 12px; margin: 10px 0 0; word-break: break-all; }
.link-row { display:flex; flex-wrap:wrap; gap:10px; margin-top: 12px; }
.link-row a { font-size: 13px; background: var(--brand-soft); padding: 5px 10px; border-radius: 999px; }
.evidence-grid, .card-grid { display: grid; gap: 16px; }
.card-grid.two { grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); }
.evidence-grid { grid-template-columns: repeat(auto-fit, minmax(290px, 1fr)); }
.evidence-card, .insight-card { border: 1px solid var(--line); border-radius: var(--radius); padding: 20px; background: var(--white); }
.evidence-card:hover, .insight-card:hover { box-shadow: 0 8px 24px rgba(24,39,75,.06); }
.evidence-top { display:flex; justify-content:space-between; gap:8px; align-items:center; margin-bottom: 8px; }
.platform { font-size: 12px; font-weight: 700; color: var(--teal); background: #e9f7f5; padding: 3px 8px; border-radius: 999px; }
.evidence-index, .card-index { font-size: 11px; color: #94a3b8; letter-spacing: .08em; }
.snippet { font-size: 13px; color: #64748b; max-height: 190px; overflow: hidden; }
.takeaway { background: #fffaf0; border-left: 3px solid #f59e0b; padding: 8px 10px; font-size: 13px; }
.mini-list { font-size: 13px; margin-top: 10px; }
.mini-list ul { margin: 5px 0 0 18px; padding: 0; }
.insight-card { position: relative; padding-top: 38px; }
.insight-card .card-index { position: absolute; top: 16px; left: 20px; }
.insight-card.strength { border-top: 4px solid #0f766e; }
.insight-card p, .gap-card p, .knowledge-card p, .drill-card p { margin: 10px 0 0; font-size: 14px; color: #465568; }
.quote { background: #f4f7fb; border-radius: 10px; padding: 10px 12px; }
.gap-list, .knowledge-list, .drill-list { display: grid; gap: 14px; }
.gap-card, .knowledge-card, .drill-card { border: 1px solid var(--line); border-radius: 16px; padding: 20px; background: #fff; }
.gap-head, .knowledge-head, .timeline-head, .drill-q { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.severity { font-size: 11px; font-weight: 700; border-radius: 999px; padding: 3px 8px; }
.severity.high { color: var(--red); background: #feeceb; }
.severity.medium { color: var(--amber); background: #fff5e6; }
.severity.low { color: var(--teal); background: #e9f7f5; }
.gap-compare { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-top: 12px; }
.gap-compare div { background: var(--paper); border-radius: 12px; padding: 12px; }
.gap-compare span { font-size: 11px; color: var(--muted); }
.gap-compare p { margin: 4px 0 0; font-size: 13px; }
.action-block { margin-top: 12px; font-size: 13px; }
.action-block ol { margin: 6px 0 0 18px; padding: 0; }
.priority { font-size: 11px; font-weight: 800; background: var(--brand-soft); color: #1240a0; border-radius: 8px; padding: 3px 7px; }
.hours { margin-left: auto; font-size: 11px; color: var(--muted); }
.two-col { display: grid; grid-template-columns: 1fr 1fr; gap: 18px; margin-top: 12px; }
.two-col ul { margin: 6px 0 0 18px; padding: 0; font-size: 13px; }
.resource-list { margin-top: 14px; font-size: 12px; }
.resource-line { display:flex; justify-content:space-between; gap: 12px; border-top: 1px dashed #e2e8f0; padding: 7px 0; }
.timeline { position: relative; padding-left: 26px; }
.timeline:before { content:""; position:absolute; left:8px; top:8px; bottom:8px; width:2px; background:#dbe7f7; }
.timeline-item { position: relative; margin-bottom: 20px; }
.timeline-dot { position:absolute; left:-26px; top:3px; width:18px; height:18px; border-radius:50%; background:var(--brand); color:#fff; font-size:11px; font-weight:800; display:flex; align-items:center; justify-content:center; }
.timeline-body { background:#fff; border:1px solid var(--line); border-radius:16px; padding:18px 20px; }
.weeks { margin-left:auto; font-size:12px; color:var(--muted); }
.timeline-body ul { margin:8px 0 0 18px; padding:0; font-size:13px; }
.deliverable { margin-top:10px; background:var(--paper); border-radius:10px; padding:9px 11px; font-size:13px; }
.drill-q span { font-size:11px; font-weight:800; color:var(--brand); background:var(--brand-soft); border-radius:8px; padding:3px 7px; }
.meta-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(180px,1fr)); gap:10px; }
.meta-grid div { background:var(--paper); border-radius:12px; padding:12px; }
.meta-grid span { display:block; font-size:11px; color:var(--muted); }
.meta-grid strong { font-size:14px; }
.source-box, .limit-box { margin-top:14px; border:1px solid var(--line); border-radius:14px; padding:16px; font-size:13px; }
.source-box p, .limit-box p { margin:6px 0; }
.limit-box ul { margin:6px 0 0 18px; padding:0; }
.empty { color:var(--muted); background:var(--paper); border:1px dashed #cbd5e1; border-radius:14px; padding:16px; font-size:14px; }
.footer { max-width:1120px; margin:0 auto 28px; padding:0 24px; color:#7a8796; font-size:12px; text-align:center; }
@media (max-width: 720px) {
  .project-hero, .gap-compare, .two-col { grid-template-columns: 1fr; }
  .hero { padding: 44px 22px 38px; }
  .layout { padding: 0 12px; }
  .sheet { padding: 12px 18px 28px; border-radius: 18px; }
  .toc { position: static; }
}
@media print {
  body { background: #fff; }
  .hero { padding: 28px 24px; print-color-adjust: exact; -webkit-print-color-adjust: exact; }
  .layout { margin: 12px auto; padding: 0; }
  .sheet { box-shadow: none; border-radius: 0; padding: 0 10px; }
  .toc, .footer { display: none; }
  .section { break-inside: avoid; padding-top: 24px; }
  a { color: #0f3d91; }
}
"""


def _normalize_inputs(args: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    target = args.get("target") if isinstance(args.get("target"), dict) else {}
    project = args.get("project") if isinstance(args.get("project"), dict) else {}
    evidence = _items(args.get("interviewEvidence"))
    strengths = _items(args.get("strengths"))
    gaps = _items(args.get("gaps"))
    knowledge = _items(args.get("knowledge"))
    path = _items(args.get("learningPath"))
    drills = _items(args.get("interviewDrill"))
    meta = args.get("metadata") if isinstance(args.get("metadata"), dict) else {}
    return target, project, evidence, strengths, gaps, knowledge, path, drills, meta


def run(args: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    target, project, evidence, strengths, gaps, knowledge, path, drills, meta = _normalize_inputs(args)
    title = _text(args.get("title")) or (
        f"{_text(project.get('name')) or '项目'} · {_text(target.get('role')) or _text(target.get('technology')) or '技术'}学习诊断"
    )
    match_score = args.get("matchScore")
    try:
        match_value = int(float(match_score)) if match_score not in (None, "") else None
    except (TypeError, ValueError):
        match_value = None
    match_value = max(0, min(100, match_value)) if match_value is not None else None

    hero_chips = []
    for part in (
        _text(target.get("technology")),
        _text(target.get("role")),
        _text(target.get("level")),
        _text(project.get("name")),
    ):
        if part:
            hero_chips.append(f'<span class="hero-chip">{_esc(part)}</span>')
    hero_score = ""
    if match_value is not None:
        hero_score = f'<div class="score"><strong>{match_value}</strong><span>项目-岗位匹配度<br/>基于项目证据与面经焦点</span></div>'

    sources = _items(args.get("sources")) or [
        {"label": _text(item.get("title")), "url": item.get("url")}
        for item in evidence
        if _text(item.get("title")) and _text(item.get("url"))
    ]
    toc = [
        ("target", "目标画像"),
        ("project", "项目全景"),
        ("evidence", "面经证据"),
        ("strengths", "项目亮点"),
        ("gaps", "缺失项"),
        ("knowledge", "知识补齐"),
        ("path", "学习路径"),
        ("drill", "追问演练"),
        ("meta", "证据与限制"),
    ]
    toc_html = "".join(f'<a href="#{anchor}">{label}</a>' for anchor, label in toc)

    body = "".join(
        [
            _target_section(target),
            _project_section(project),
            _evidence_section(evidence),
            _strengths_section(strengths),
            _gaps_section(gaps),
            _knowledge_section(knowledge),
            _path_section(path),
            _drill_section(drills),
            _meta_section(meta, sources),
        ]
    )
    summary = _text(args.get("summary")) or _text(target.get("summary")) or "用项目真实实现回答面试追问，并把缺失项转成可验证的学习产物。"

    document = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<meta name="color-scheme" content="light"/>
<title>{_esc(title)}</title>
<style>{CSS}</style>
</head>
<body>
<header class="hero">
  <div class="hero-inner">
    <div class="eyebrow">Project Learning Diagnosis</div>
    <h1>{_esc(title)}</h1>
    <p>{_esc(summary)}</p>
    <div class="hero-chips">{''.join(hero_chips)}</div>
    {hero_score}
  </div>
</header>
<main class="layout">
  <div class="sheet">
    <nav class="toc">{toc_html}</nav>
    {body}
  </div>
</main>
<footer class="footer">本报告由项目学习 Agent 生成：项目证据来自真实代码/配置，面经来自公开搜索摘要，推断部分已在正文与限制中标注。</footer>
</body>
</html>
"""
    artifact_dir = Path(context.get("artifact_dir") or "data/artifacts").expanduser().resolve()
    stem = _text(args.get("output_name")).strip()
    if stem.lower().endswith(".html"):
        stem = stem[:-5]
    stem = re.sub(r"[^0-9A-Za-z_-]+", "_", stem).strip("_")[:48] or "project_learning_report"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    file_name = f"{stem}_{stamp}_{uuid.uuid4().hex[:6]}.html"
    try:
        artifact_dir.mkdir(parents=True, exist_ok=True)
        target_path = artifact_dir / file_name
        target_path.write_text(document, encoding="utf-8")
    except OSError as exc:
        raise ReportError(f"学习报告落盘失败: {exc}", "LEARNING_REPORT_WRITE_FAILED") from exc

    return {
        "ok": True,
        "title": title,
        "path": str(target_path),
        "fileName": file_name,
        "downloadUrl": f"/api/artifacts/{quote(file_name)}",
        "bytes": target_path.stat().st_size,
        "format": "html",
        "mediaType": "text/html",
        "sections": ["target", "project", "evidence", "strengths", "gaps", "knowledge", "path", "drill", "meta"],
        "evidenceCount": len(evidence),
        "gapCount": len(gaps),
        "matchScore": match_value,
    }
