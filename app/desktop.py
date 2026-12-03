"""拾光原生桌面入口，不运行 HTTP 服务。"""
import asyncio
import threading
import inspect
import json
import logging
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from PySide6.QtCore import QThread, Signal, QTimer, QSaveFile, QIODevice, Qt
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QFormLayout, QLabel, QPushButton, QLineEdit, QPlainTextEdit, QSpinBox, QComboBox,
    QTabWidget, QMessageBox, QFileDialog, QDialog, QDialogButtonBox, QListWidget,
    QFrame, QSplitter, QInputDialog, QGroupBox, QScrollArea, QLayout)

from agent.service import NovelService
from app.config import APP_NAME
from app.model_settings import ModelSettings, SettingsStore
from llm.client import OpenAIWriter, DemoWriter
from models.domain import Project, Memory, OutlinePreferences
from app.desktop_theme import STYLE
from memory.planning import build_planning_context
from memory.context import encode
from memory.budget import request_cost, input_budget
from storage.repository import Repository
from llm.errors import ModelError
from app.guidance import explain_error,memory_issue
from models.guidance import Selection, RuntimeContext, EditorContext
from agent.status_reader import StatusReader
from agent.next_action import NextActionResolver
from app.guidance_panel import GuidancePanel
from app.volume_review_panel import VolumeReviewPanel
from agent.review_policy import report_state


class Job(QThread):
    progress = Signal(str)
    succeeded = Signal(object)
    failed = Signal(object)

    def __init__(self, repo, settings, action, parent=None):
        super().__init__(parent)
        self.repo, self.settings, self.action = repo, settings, action

    def run(self):
        async def execute():
            writer = DemoWriter() if self.settings.mode == 'demo' else OpenAIWriter(self.settings)
            try:
                result = self.action(NovelService(self.repo, writer))
                return await result if inspect.isawaitable(result) else result
            finally:
                if getattr(writer, 'client', None):
                    await writer.client.close()
        try:
            self.succeeded.emit(asyncio.run(execute()))
        except Exception as exc:
            logging.getLogger(__name__).warning('desktop job failed: %s', type(exc).__name__)
            message = str(exc)
            key = self.settings.key.get_secret_value()
            if key:
                message = message.replace(key, '[密钥已隐藏]')
            if isinstance(exc,ModelError):
                self.failed.emit(ModelError(message[:1500],code=exc.code,details=exc.details,reference=exc.reference))
            else:self.failed.emit(message[:1500])


def button(text, callback, layout):
    widget = QPushButton(text)
    widget.clicked.connect(lambda: callback())
    layout.addWidget(widget)
    if text.startswith('AI ') or text in ('确认分卷规划','确认生效','保存并应用','确认定稿并更新记忆','确认大纲，生成正文'):
        widget.setProperty('primary', True)
    return widget


def spin(value=1, maximum=10000000):
    widget = QSpinBox()
    widget.setRange(1, maximum)
    widget.setValue(value)
    return widget


class ApiDialog(QDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.setWindowTitle('大模型 API 设置')
        self.resize(650, 440)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.mode = QComboBox(); self.mode.addItems(['openai', 'demo'])
        self.protocol = QComboBox(); self.protocol.addItems(['responses', 'chat'])
        self.base = QLineEdit(); self.model = QLineEdit(); self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.timeout = spin(120, 600); self.timeout.setMinimum(5)
        self.reasoning=QComboBox()
        for label,value in [('低（正文推荐）','low'),('关闭','none'),('中','medium'),('高','high'),('最高','xhigh'),('服务商默认（兼容）','auto')]:self.reasoning.addItem(label,value)
        self.memory_reasoning=QComboBox()
        for label,value in [('关闭（记忆推荐）','none'),('低','low'),('中','medium'),('高','high'),('最高','xhigh'),('服务商默认（兼容）','auto')]:self.memory_reasoning.addItem(label,value)
        settings = owner.settings
        self.mode.setCurrentText(settings.mode); self.protocol.setCurrentText(settings.api_mode)
        self.base.setText(settings.base_url); self.model.setText(settings.model)
        self.key.setText(settings.key.get_secret_value()); self.timeout.setValue(settings.timeout)
        self.reasoning.setCurrentIndex(self.reasoning.findData(settings.chapter_reasoning))
        self.memory_reasoning.setCurrentIndex(self.memory_reasoning.findData(settings.memory_reasoning))
        presets = QHBoxLayout()
        button('OpenAI 地址', lambda: self.base.setText('https://api.openai.com/v1'), presets)
        button('千问北京地址', lambda: self.base.setText('https://dashscope.aliyuncs.com/compatible-mode/v1'), presets)
        layout.addLayout(presets)
        for name, field in [('运行模式（demo 为固定示例）', self.mode), ('接口协议', self.protocol), ('API 基础地址', self.base), ('模型名称', self.model), ('API 密钥', self.key), ('超时秒数', self.timeout),('正文思考强度',self.reasoning),('记忆整理思考强度',self.memory_reasoning)]:
            form.addRow(name, field)
        layout.addLayout(form)
        hint = QLabel('正文与记忆的思考强度独立设置；记忆整理默认关闭，设定与大纲保持默认。\n不同模型支持的档位不同，若接口拒绝该参数，请选择“服务商默认”。\n保存后下一次任务立即生效；密钥保存在系统凭据库。')
        hint.setWordWrap(True); layout.addWidget(hint)
        self.result = QLabel('测试会发送两次短请求，可能产生少量 API 费用。'); layout.addWidget(self.result)
        self.controls = QWidget(); row = QHBoxLayout(self.controls)
        button('测试连接', self.test, row); button('保存并应用', self.save, row)
        button('关闭', self.reject, row); layout.addWidget(self.controls)

    def value(self):
        return ModelSettings(mode=self.mode.currentText(), api_mode=self.protocol.currentText(), base_url=self.base.text(),
                             model=self.model.text().strip(), key=self.key.text().strip(), timeout=self.timeout.value(),chapter_reasoning=self.reasoning.currentData(),memory_reasoning=self.memory_reasoning.currentData())

    def save(self):
        try:
            value = self.value()
            self.owner.store.save(value)
            self.owner.settings = value
            self.owner.statusBar().showMessage('API 设置已保存，下一次任务立即生效')
            self.accept()
        except Exception:
            self.result.setText('保存失败：请检查地址、模型、密钥，以及系统凭据库是否可用。')

    def test(self):
        try:
            value = self.value()
        except Exception:
            self.result.setText('配置格式无效，请检查 API 地址及必填项。'); return
        async def action(service):
            await service.writer.text('rewrite', '{"request":"连接测试，只回复成功"}')
            await service.writer.structured('memory', '{"request":"JSON连接测试，summary填测试，其余数组为空"}', Memory)
            return '文本生成和结构化输出均通过（尚未保存配置）'
        self.owner.submit(action, lambda result: self.result.setText(result), settings=value, done=lambda: self.controls.setEnabled(True))
        if self.owner.job:
            self.controls.setEnabled(False)

    def reject(self):
        if self.owner.job:
            return
        super().reject()


class Window(QMainWindow):
    def __init__(self, repo, store):
        super().__init__()
        if sys.platform == 'win32' and not QFontDatabase.families():
            font = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts' / 'msyh.ttc'
            if font.exists(): QFontDatabase.addApplicationFont(str(font))
        self.setFont(QFont('Microsoft YaHei', 10))
        self.setStyleSheet(STYLE)
        self.repo, self.store = repo, store
        self.settings = store.load()
        self.state = None; self.job = None; self.loading = False
        self.runtime = RuntimeContext()
        self.review_stop = threading.Event()
        self.doc_key = 'settings'; self.chapter_number = 1
        self.recovery = {}; self.dirty = False
        self.setWindowTitle(APP_NAME); self.resize(1280, 900); self.setMinimumSize(1000, 720)
        root = QWidget(); layout = QVBoxLayout(root); layout.setContentsMargins(20,18,20,12); layout.setSpacing(16); self.setCentralWidget(root)
        top = QHBoxLayout(); self.projects = QComboBox(); self.projects.setMinimumWidth(230)
        brand=QLabel('拾光'); brand.setObjectName('brand'); top.addWidget(brand)
        tagline=QLabel('让故事慢慢成形'); tagline.setObjectName('muted'); top.addWidget(tagline); top.addStretch()
        top.addWidget(QLabel('当前小说')); top.addWidget(self.projects)
        self.new_title = QLineEdit(self); self.new_title.hide()
        button('新建小说', self.ask_project, top)
        self.api_button = button('大模型 API 设置', self.api_settings, top)
        button('连续创作',self.open_creation_tasks,top)
        layout.addLayout(top)
        content=QHBoxLayout(); content.setSpacing(18); layout.addLayout(content,1)
        self.navigation=QListWidget(); self.navigation.setObjectName('navigation'); self.navigation.setFixedWidth(150)
        self.navigation.addItems(['创作总览','故事规划','章节写作','记忆与检查']); content.addWidget(self.navigation)
        area=QVBoxLayout(); area.setSpacing(8); content.addLayout(area,1)
        self.page_title=QLabel('项目管理'); self.page_title.setObjectName('pageTitle'); area.addWidget(self.page_title)
        self.summary = QLabel('请选择或创建小说项目'); self.summary.setObjectName('muted'); self.summary.setWordWrap(True); area.addWidget(self.summary)
        self.journey=QLabel('准备故事 → 分卷规划 → 逐章写作 → 记忆同步'); self.journey.setObjectName('journey'); self.journey.setWordWrap(True); area.addWidget(self.journey)
        self.guidance_panel = GuidancePanel(); area.addWidget(self.guidance_panel)
        self.guidance_panel.requested.connect(self.execute_guidance)
        self.stop_review_button=QPushButton("本步完成后停止验收"); area.addWidget(self.stop_review_button)
        self.stop_review_button.hide();self.stop_review_button.clicked.connect(self.review_stop.set)
        self.tabs = QTabWidget(); self.tabs.tabBar().hide(); area.addWidget(self.tabs,1)
        self.navigation.currentRowChanged.connect(self.tabs.setCurrentIndex)
        self.tabs.currentChanged.connect(lambda index:(self.navigation.setCurrentRow(index),self.page_title.setText(self.tabs.tabText(index))))
        self.navigation.setCurrentRow(0)
        self.project_form = QFormLayout(); self.project_fields = {}
        self.project_form.setContentsMargins(24,24,24,24); self.project_form.setSpacing(18)
        project = QWidget(); project.setLayout(self.project_form); project_scroll=QScrollArea(); project_scroll.setWidgetResizable(True); project_scroll.setWidget(project); project_scroll.setFrameShape(QFrame.Shape.NoFrame); self.tabs.addTab(project_scroll, '创作总览')
        self.continue_button=QPushButton('开始准备故事'); self.continue_button.setProperty('primary',True); self.continue_button.clicked.connect(self.continue_work); self.project_form.addRow(self.continue_button)
        self.overview_hint=QLabel('先准备设定与主线，再分配各卷职责。日常创作集中在章节页。'); self.overview_hint.setWordWrap(True); self.project_form.addRow(self.overview_hint)
        labels = {'title':'小说名称', 'genre':'题材', 'description':'创作想法 / 简介', 'target_readers':'目标读者', 'narrative_perspective':'叙事视角', 'writing_style':'语言风格', 'target_total_words':'目标总字数', 'target_chapter_words':'单章目标字数'}
        for key, label in labels.items():
            field = spin(2000) if key.endswith('words') else QLineEdit()
            self.project_fields[key] = field; self.project_form.addRow(label, field)
        b = QPushButton('保存项目信息'); b.clicked.connect(self.save_project); self.project_form.addRow(b)
        b = QPushButton('导出正式章节 Markdown'); b.clicked.connect(self.export); self.project_form.addRow(b)
        docs = QWidget(); planning_layout=QVBoxLayout(docs); planning_layout.setContentsMargins(16,16,16,16); self.tabs.addTab(docs, '故事规划')
        planning_hint=QLabel('先确定故事方向，再分配各卷职责。分卷候选可检查衔接，确认后再进入章节写作。'); planning_hint.setWordWrap(True); planning_layout.addWidget(planning_hint)
        self.planning_tabs=QTabWidget(); planning_layout.addWidget(self.planning_tabs,1)
        editing=QWidget(); outer=QHBoxLayout(editing); outer.setContentsMargins(12,12,12,12); self.planning_tabs.addTab(editing,'设定与大纲')
        roadmap_page=QWidget(); roadmap_layout=QVBoxLayout(roadmap_page); self.planning_tabs.addTab(roadmap_page,'全书分卷规划')
        hint=QLabel('每卷填写时间、起点、独有任务、终点及人物变化。已有大纲不会自动被替换；AI 建议先保存为候选。'); hint.setWordWrap(True); roadmap_layout.addWidget(hint)
        self.roadmap_budget=QLabel(); self.roadmap_budget.setWordWrap(True); roadmap_layout.addWidget(self.roadmap_budget)
        self.roadmap=QPlainTextEdit(); self.roadmap.setPlaceholderText('可直接填写 Markdown 表格：\n| 卷号 | 时间范围 | 起点 | 独有任务 | 终点 | 人物变化 |\n|---|---|---|---|---|---|'); roadmap_layout.addWidget(self.roadmap,1)
        self.roadmap_state=QLabel('尚未确认规划'); self.roadmap_state.setWordWrap(True); roadmap_layout.addWidget(self.roadmap_state)
        roadmap_actions=QHBoxLayout(); roadmap_layout.addLayout(roadmap_actions)
        button('AI 建议分卷规划',self.generate_roadmap,roadmap_actions)
        button('保存规划候选',lambda:self.save_roadmap(False),roadmap_actions)
        button('确认分卷规划',lambda:self.save_roadmap(True),roadmap_actions)
        button('展开当前分卷',self.open_volume,roadmap_actions)
        button('已人工复核相关分卷',self.acknowledge_planning,roadmap_actions)
        doc_split=QSplitter(Qt.Orientation.Horizontal); outer.addWidget(doc_split)
        config=QWidget(); config.setObjectName('planningConfig'); config.setMinimumWidth(225); dl=QVBoxLayout(config); dl.setContentsMargins(0,0,12,0); dl.setSpacing(12); dl.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize); config_scroll=QScrollArea(); config_scroll.setWidgetResizable(True); config_scroll.setFrameShape(QFrame.Shape.NoFrame); config_scroll.setMinimumWidth(265); config_scroll.setMaximumWidth(330); config_scroll.setWidget(config); doc_split.addWidget(config_scroll)
        heading=QLabel('创作规划'); heading.setStyleSheet('font-size:16px;font-weight:600;'); dl.addWidget(heading)
        row = QHBoxLayout(); self.kind = QComboBox()
        for label, key in [('基础设定','settings'),('全书大纲','main'),('分卷大纲','volume'),('章节大纲','outline')]: self.kind.addItem(label,key)
        dl.addWidget(QLabel('文档类型')); dl.addWidget(self.kind)
        self.doc_index = spin(); self.index_label=QLabel('卷号 / 章节号'); dl.addWidget(self.index_label); dl.addWidget(self.doc_index)
        self.outline_options=QWidget(); options=QFormLayout(self.outline_options); options.setContentsMargins(0,0,0,0); options.setSpacing(12)
        self.outline_words=spin(1000,6000); self.outline_words.setMinimum(200); self.outline_words.setSingleStep(100); self.outline_words.setSuffix(' 字')
        self.outline_detail=QComboBox(); self.outline_detail.addItems(['简明','标准','详细'])
        options.addRow('目标字数',self.outline_words); options.addRow('详细程度',self.outline_detail); dl.addWidget(self.outline_options)
        self.scope_hint=QLabel(); self.scope_hint.setWordWrap(True); self.scope_hint.setObjectName('muted'); dl.addWidget(self.scope_hint)
        dl.addWidget(QLabel('补充要求（可选）'))
        self.idea = QLineEdit(); self.idea.setPlaceholderText('例如：突出人物成长与核心转折'); dl.addWidget(self.idea)
        row=QVBoxLayout(); dl.addLayout(row); button('AI 生成 / 重新生成', self.generate_document, row); dl.addStretch()
        note=QLabel('生成结果先保存为候选。\n审阅满意后，再确认生效。'); note.setObjectName('muted'); note.setWordWrap(True); dl.addWidget(note)
        editor_panel=QWidget(); editor_layout=QVBoxLayout(editor_panel); editor_layout.setContentsMargins(8,0,0,0); doc_split.addWidget(editor_panel); doc_split.setStretchFactor(1,1)
        self.document_heading=QLabel('基础设定'); editor_layout.addWidget(self.document_heading)
        self.audit_budget=QLabel(); self.audit_budget.setWordWrap(True); editor_layout.addWidget(self.audit_budget)
        self.document = QPlainTextEdit(); self.document.setPlaceholderText('在左侧填写要求并生成，或直接编辑内容。'); editor_layout.addWidget(self.document,1)
        row = QHBoxLayout(); editor_layout.addLayout(row)
        self.audit_button=button('检查修订',self.audit_current_volume,row)
        button('问题与历史',self.show_volume_review,row)
        self.document_count=QLabel('0 字符'); self.document_count.setObjectName('muted'); row.addWidget(self.document_count); row.addStretch()
        button('保存候选', lambda: self.save_document(False), row); button('确认生效', lambda: self.save_document(True), row)
        self.auto_review=QComboBox();self.auto_review.addItems(['生成后自动检查并最多修订两轮','生成后只检查','仅生成候选'])
        self.auto_review.setToolTip('分卷检查不会自动采用正式版本；可在步骤边界停止。');dl.addWidget(self.auto_review)
        self.planning_report=QPlainTextEdit(); self.planning_report.setReadOnly(True); self.planning_report.setMaximumHeight(150); self.planning_report.setPlaceholderText('检查时间倒退、重复事件与人物成长重置。AI 建议仍需人工核对。'); editor_layout.addWidget(self.planning_report)
        chapters = QWidget(); shell=QHBoxLayout(chapters); self.tabs.addTab(chapters, '章节写作')
        sidebar=QWidget(); sidebar.setMaximumWidth(215); sidebar.setMinimumWidth(175); side=QVBoxLayout(sidebar); shell.addWidget(sidebar)
        side.addWidget(QLabel('分卷与章节'))
        self.chapter_list=QListWidget(); side.addWidget(self.chapter_list,1)
        self.next_button=button('开始下一章',self.begin_next,side)
        batch=QGroupBox('批量规划（可选）'); batch.setCheckable(True); batch.setChecked(False); batch_outer=QVBoxLayout(batch); batch_content=QWidget(); batch_layout=QVBoxLayout(batch_content); batch_layout.setContentsMargins(0,0,0,0); batch_outer.addWidget(batch_content); batch_content.hide(); batch.toggled.connect(batch_content.setVisible); side.addWidget(batch)
        self.plan_count=spin(5,30); batch_layout.addWidget(QLabel('本次建议规划章数')); batch_layout.addWidget(self.plan_count)
        button('AI 建议章节清单',self.propose_plan,batch_layout)
        button('审阅并建立章节清单',self.review_plan,batch_layout)
        button('规划下一卷',self.plan_next_volume,side)
        stage=QWidget(); cl=QVBoxLayout(stage); cl.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize); stage_scroll=QScrollArea(); stage_scroll.setWidgetResizable(True); stage_scroll.setFrameShape(QFrame.Shape.NoFrame); stage_scroll.setWidget(stage); shell.addWidget(stage_scroll,1)
        cl.setContentsMargins(20,20,20,20); cl.setSpacing(12)
        row = QHBoxLayout(); self.number = spin(); self.volume = spin(); self.chapter_title = QLineEdit(); self.target = spin(2000,20000)
        self.number.setMaximumWidth(90); self.volume.setMaximumWidth(90); self.target.setMaximumWidth(120)
        self.chapter_title.setPlaceholderText('章节名称')
        for label, widget in [('章节',self.number),('分卷',self.volume),('目标字数',self.target)]: row.addWidget(QLabel(label)); row.addWidget(widget)
        button('加载章节', self.change_chapter, row); cl.addLayout(row)
        title_row=QHBoxLayout(); title_row.addWidget(QLabel('章节名称')); title_row.addWidget(self.chapter_title,1); cl.addLayout(title_row)
        self.chapter_status=QLabel(); self.chapter_status.setWordWrap(True); cl.addWidget(self.chapter_status)
        guide_row=QHBoxLayout();cl.addLayout(guide_row)
        self.chapter_retry=button('重试整理记忆',self.retry_memory,guide_row)
        self.chapter_settings=button('打开模型设置',self.api_settings,guide_row)
        self.chapter_details=button('查看失败详情',lambda:self.show_issue(memory_issue(self.state),memory=True),guide_row)
        self.chapter_prerequisite=button('去确认设定与大纲',lambda:self.navigation.setCurrentRow(1),guide_row)
        self.chapter_go_plan=button('去确认本章大纲',lambda:self.chapter_steps.setCurrentIndex(0),guide_row)
        self.chapter_steps=QTabWidget(); cl.addWidget(self.chapter_steps,1)
        planning=QWidget(); pl=QVBoxLayout(planning); self.chapter_steps.addTab(planning,'1  本章规划')
        self.chapter_context=QPlainTextEdit(); self.chapter_context.setReadOnly(True); self.chapter_context.setMaximumHeight(140); reference=QGroupBox('本卷与前文参考（可选）'); reference.setCheckable(True); reference.setChecked(False); reference_layout=QVBoxLayout(reference); reference_layout.addWidget(self.chapter_context); self.chapter_context.hide(); reference.toggled.connect(self.chapter_context.setVisible); pl.addWidget(reference)
        self.extra = QLineEdit(); self.extra.setPlaceholderText('本章目标 / 额外要求，可直接让 AI 提出建议'); pl.addWidget(self.extra)
        row=QHBoxLayout(); pl.addLayout(row); row.addWidget(QLabel('大纲目标字数'))
        self.chapter_outline_words=spin(400,6000); self.chapter_outline_words.setMinimum(200); row.addWidget(self.chapter_outline_words)
        self.chapter_outline_detail=QComboBox(); self.chapter_outline_detail.addItems(['简明','标准','详细']); self.chapter_outline_detail.setCurrentText('详细'); row.addWidget(self.chapter_outline_detail)
        self.outline=QPlainTextEdit(); self.outline.setMinimumHeight(160); self.outline.setPlaceholderText('点击生成本章大纲，审阅后即可确认并生成正文。'); pl.addWidget(self.outline,1)
        row=QHBoxLayout(); pl.addLayout(row)
        self.generate_outline_button=button('生成 / 重写本章大纲',self.generate_chapter_outline,row)
        button('保存大纲候选',self.save_chapter_outline,row)
        self.accept_generate_button=button('确认大纲，生成正文',self.accept_outline_generate,row)
        writing=QWidget(); cl=QVBoxLayout(writing); self.chapter_steps.addTab(writing,'2  正文审阅')
        self.body = QPlainTextEdit(); self.body.setMinimumHeight(200); self.body.setPlaceholderText('确认章节大纲后生成正文。修改满意后，再确认定稿。'); cl.addWidget(self.body,1)
        row = QHBoxLayout(); cl.addLayout(row)
        button('保存草稿 / 章节信息', self.save_chapter, row)
        self.generate_body_button=button('AI 创作 / 整章重写', self.generate_chapter, row)
        button('确认定稿并更新记忆', self.finalize, row)
        self.rewrite_instruction = QLineEdit(); self.rewrite_instruction.setPlaceholderText('选择正文段落后填写修改要求'); cl.addWidget(self.rewrite_instruction)
        row = QHBoxLayout(); cl.addLayout(row); button('修改选中段落', self.rewrite, row)
        self.partial_box=QGroupBox('未完成候选（点击展开，不会自动覆盖草稿或进入记忆）')
        self.partial_box.setCheckable(True);self.partial_box.setChecked(False)
        partial_outer=QVBoxLayout(self.partial_box);self.partial_content=QWidget();partial_layout=QVBoxLayout(self.partial_content)
        partial_layout.setContentsMargins(0,0,0,0);partial_outer.addWidget(self.partial_content)
        self.partial_content.hide();self.partial_box.toggled.connect(self.partial_content.setVisible)
        self.partial_pick=QComboBox();partial_layout.addWidget(self.partial_pick)
        self.partial_text=QPlainTextEdit();self.partial_text.setReadOnly(True);self.partial_text.setMaximumHeight(160);partial_layout.addWidget(self.partial_text)
        self.partial_hint=QPlainTextEdit();self.partial_hint.setReadOnly(True);self.partial_hint.setMaximumHeight(100);partial_layout.addWidget(self.partial_hint)
        button('采用为待补全草稿',self.adopt_partial,partial_layout);cl.addWidget(self.partial_box)
        self.partial_pick.currentIndexChanged.connect(self.load_partial)
        mem = QWidget(); ml = QVBoxLayout(mem); ml.setContentsMargins(20,20,20,20); ml.setSpacing(12); self.tabs.addTab(mem, '记忆与检查')
        self.memory_pick = QComboBox(); ml.addWidget(self.memory_pick)
        self.memory_text = QPlainTextEdit(); ml.addWidget(self.memory_text)
        row = QHBoxLayout(); ml.addLayout(row)
        button('保存记忆修订', self.save_memory, row); button('重试 / 恢复记忆同步', self.retry_memory, row)
        self.query = QLineEdit(); self.query.setPlaceholderText('历史正文关键词'); ml.addWidget(self.query)
        row = QHBoxLayout(); ml.addLayout(row); button('检索历史章节', self.search, row)
        self.history = QPlainTextEdit(); self.history.setReadOnly(True); ml.addWidget(self.history)
        self.timer = QTimer(self); self.timer.setSingleShot(True); self.timer.setInterval(1500); self.timer.timeout.connect(self.stash)
        self.roadmap.textChanged.connect(self.edited)
        self.document.textChanged.connect(lambda:self.planning_report.setPlainText('候选内容已修改，请重新检查衔接。') if self.kind.currentData()=='volume' else None)
        self.document.textChanged.connect(self.edited); self.body.textChanged.connect(self.edited)
        self.outline.textChanged.connect(self.edited); self.chapter_outline_words.valueChanged.connect(self.edited); self.chapter_outline_detail.currentTextChanged.connect(self.edited)
        self.document.textChanged.connect(lambda:self.link_outline(True))
        self.outline.textChanged.connect(lambda:self.link_outline(False))
        self.document.textChanged.connect(lambda:self.document_count.setText(f'{len("".join(self.document.toPlainText().split()))} 字符'))
        self.outline_words.valueChanged.connect(self.edited); self.outline_detail.currentTextChanged.connect(self.edited)
        for field in list(self.project_fields.values()) + [self.chapter_title,self.volume,self.extra,self.idea]:
            (field.valueChanged if isinstance(field,QSpinBox) else field.textChanged).connect(self.edited)
        self.projects.currentIndexChanged.connect(self.select_project)
        self.kind.currentIndexChanged.connect(self.change_document); self.doc_index.valueChanged.connect(self.change_document)
        self.memory_pick.currentIndexChanged.connect(self.load_memory)
        self.chapter_list.currentRowChanged.connect(self.choose_chapter)
        self.tabs.currentChanged.connect(self.update_guidance)
        self.planning_tabs.currentChanged.connect(self.update_guidance)
        self.volume.valueChanged.connect(self.update_guidance)
        self.refresh_projects()

    def open_creation_tasks(self):
        if not self.state:return
        from app.creation_task_panel import CreationTaskPanel
        if getattr(self,'creation_panel',None) and self.creation_panel.isVisible():self.creation_panel.raise_();return
        self.creation_panel=CreationTaskPanel(self);self.creation_panel.show()

    def update_planning_budget(self):
        if not self.state:return
        def preview(task, extra=None):
            try:
                data=build_planning_context(self.state,task,extra,validate=False)
                cost=request_cost(task,encode(data));limit=input_budget()
                coverage=data['coverage'];included=len(coverage['history_included'])
                omitted=sum(len(v) for v in coverage['volume_sections_omitted'].values())
                return (f'本地预计输入 {cost:,} / 可用 {limit:,} tokens' + (' · 超出预算' if cost>limit else ' · 预算内') +
                        f'；历史摘要 {included}/{coverage["history_total"]} 条，人物合并为最新状态（性格、能力全文未附）。' +
                        (f'分卷省略 {omitted} 个独立冲突段落，保留目标、事件、人物发展与结局。' if omitted else '')+
                        '估算非服务商计数，未发送请求。')
            except (ValueError,KeyError):return '无法估算：请核对正式设定及预算配置。'
        self.roadmap_budget.setText(preview('roadmap'))
        self.audit_budget.setVisible(self.kind.currentData()=='volume')
        if self.kind.currentData()=='volume' and self.doc_key.startswith('volume:'):
            from memory.review_context import build_review_context
            from models.review import ReviewOutput
            try:
                context,_,coverage,_=build_review_context(self.state,self.doc_key,self.document.toPlainText(),validate=False)
                cost=request_cost('volume_review',context,ReviewOutput);limit=input_budget()
                self.audit_budget.setText(f'衔接检查（结构化）：预计输入 {cost:,} / 可用 {limit:,} tokens（含报告 schema）；' + ('超出预算；' if cost>limit else '') + '资料不足：'+'、'.join(coverage['missing'])+'。本地估算，未发送请求。')
            except (ValueError,KeyError): self.audit_budget.setText('无法估算检查输入，请核对资料。')

    def guidance(self, overview=False, chapter=False):
        page = self.tabs.currentIndex()
        selection = Selection()
        editor = EditorContext()
        if chapter or (page == 2 and not overview):
            selection = Selection('chapter', number=self.chapter_number, volume=self.volume.value())
            editor = EditorContext(self.body.toPlainText(), self.outline.toPlainText())
        elif page == 1 and not overview:
            key = 'book_plan' if self.planning_tabs.currentIndex() == 1 else self.doc_key
            selection = Selection('document', key, volume=self.doc_index.value() if key.startswith('volume:') else self.volume.value())
            editor = EditorContext(self.roadmap.toPlainText() if key == 'book_plan' else self.document.toPlainText())
        return NextActionResolver.resolve(StatusReader.read(self.state, selection, self.runtime, editor))

    def update_guidance(self, *args):
        if self.loading or not hasattr(self, 'number'): return
        result = self.guidance()
        self.guidance_panel.display(result)
        overview = self.guidance(overview=True)
        self.continue_button.setText(overview.primary.label)
        self.overview_hint.setText(overview.reason)
        self.update_chapter_guidance()

    def next_action(self):
        result = self.guidance(overview=True)
        return result.primary.label, result.reason

    def continue_work(self):
        self.execute_guidance(self.guidance(overview=True).primary.id, overview=True)

    def navigate_target(self, selection):
        self.stash()
        if selection.kind == 'chapter':
            self.navigation.setCurrentRow(2); self.number.setValue(selection.number); self.load_chapter()
        else:
            self.navigation.setCurrentRow(1)
            self.planning_tabs.setCurrentIndex(1 if selection.key == 'book_plan' else 0)
            if selection.key != 'book_plan':
                kind, _, index = selection.key.partition(':')
                self.kind.setCurrentIndex(self.kind.findData(kind))
                if index: self.doc_index.setValue(int(index))
        self.update_guidance()

    def execute_guidance(self, action_id, overview=False):
        result = self.guidance(overview=overview)
        action = next((a for a in result.actions if a.id == action_id), None)
        if not action or not action.enabled: return
        if action_id == 'open_creation_tasks':self.open_creation_tasks();return
        if action_id == 'create_project': self.ask_project(); return
        if not self.state: return
        # Re-read the version before dispatch; never execute a stale recommendation.
        if self.repo.load(self.state.project.project_id).version != self.state.version:
            self.stash(); self.refresh(); self.statusBar().showMessage('项目已更新，请核对新的建议后操作'); return
        if action_id == 'open_target': self.navigate_target(result.snapshot.selection); return
        if action_id == 'open_prerequisite': self.navigate_target(Selection('document', action.target)); return
        if action_id == 'open_memory': self.navigation.setCurrentRow(3); return
        if action_id == 'retry_memory':
            self.navigation.setCurrentRow(2)
            if not overview: self.retry_memory()
            return
        if action_id in ('edit_body', 'edit_document', 'open_chapters'):
            if action_id == 'edit_body': self.navigation.setCurrentRow(2); self.chapter_steps.setCurrentIndex(1); self.body.setFocus()
            elif action_id == 'edit_document': self.document.setFocus()
            else: self.navigation.setCurrentRow(2)
            return
        callbacks = {'generate_outline':self.generate_chapter_outline, 'approve_outline':self.approve_guided_outline,
                     'generate_body':self.generate_chapter, 'finalize':self.finalize, 'begin_next':self.begin_next,
                     'audit_volume':self.audit_current_volume, 'review_plan':self.review_plan, 'show_volume_review':self.show_volume_review,
                     'generate_document':self.generate_roadmap if result.snapshot.selection.key == 'book_plan' else self.generate_document,
                     'approve_document':(lambda:self.save_roadmap(True)) if result.snapshot.selection.key == 'book_plan' else (lambda:self.save_document(True))}
        if action_id in callbacks: callbacks[action_id]()

    def approve_guided_outline(self):
        if not self.confirm('确认采用当前章节大纲？'): return
        text = self.outline.toPlainText()
        if not self.save_chapter(): return
        result = self.sync(lambda service:service.save_document(self.state.project.project_id,self.state.version,f'outline:{self.chapter_number}',text,True))
        if result: self.state=result; self.refresh()

    def open_volume(self):
        self.stash();self.navigation.setCurrentRow(1);self.planning_tabs.setCurrentIndex(0)
        self.kind.setCurrentIndex(self.kind.findData('volume'));self.doc_index.setValue(self.volume.value())

    def generate_roadmap(self):
        if not self.state:return
        self.stash();pid,version=self.state.project.project_id,self.state.version
        def success(result):
            self.recovery.pop('book_plan',None);self.state=result;self.refresh();self.dirty=True;self.stash()
        self.submit(lambda service:service.generate_book_plan(pid,version),success,message='分卷规划候选已生成，请审阅后确认。')

    def save_roadmap(self,approve=False):
        if not self.state:return
        if approve and not self.confirm('确认采用这份分卷规划？已有大纲和正文保留，后续分卷建议复核。'):return
        text=self.roadmap.toPlainText();self.stash()
        result=self.sync(lambda service:service.save_book_plan(self.state.project.project_id,self.state.version,text,approve))
        if result:
            self.recovery.pop('book_plan',None);self.state=result;self.refresh();self.dirty=True;self.stash()

    def acknowledge_planning(self):
        if not self.state or not self.confirm('确认已人工检查受影响分卷的时间、事件及人物衔接？此操作仅清除复核提醒，不修改内容。'):return
        result=self.sync(lambda service:service.acknowledge_planning_review(self.state.project.project_id,self.state.version))
        if result:self.state=result;self.refresh()

    def show_volume_review(self):
        if self.state and self.doc_key.startswith('volume:') and not self.job:
            VolumeReviewPanel(self,self.doc_key).exec()

    def audit_current_volume(self):
        if not self.state or self.kind.currentData()!='volume':return
        self.stash();pid,version,key,text=self.state.project.project_id,self.state.version,self.doc_key,self.document.toPlainText()
        self.review_stop.clear()
        rounds=0 if self.auto_review.currentIndex()==1 else 2
        def success(result):
            self.recovery.get('documents',{}).pop(key,None)
            self.state=result;self.refresh()
        self.submit(lambda service:service.review_volume(pid,version,key,text,rounds,lambda message:self.job.progress.emit(message),self.review_stop.is_set),success,message='分卷检查已结束，请查看报告与问题后人工确认。',operation='audit')

    def edited(self):
        if not self.loading and self.state:
            self.dirty = True; self.timer.start(); self.update_guidance()

    def link_outline(self,from_document):
        if self.loading or self.doc_key!=f'outline:{self.chapter_number}':return
        source,target=(self.document,self.outline) if from_document else (self.outline,self.document)
        target.blockSignals(True);target.setPlainText(source.toPlainText());target.blockSignals(False)

    def stash(self):
        if not self.state or self.loading or not self.dirty: return
        self.recovery.setdefault('documents',{})[self.doc_key] = self.document.toPlainText()
        self.recovery.setdefault('outline_preferences',{})[self.doc_key] = dict(target_words=self.outline_words.value(),detail=self.outline_detail.currentText(),request=self.idea.text())
        self.recovery.setdefault('chapters',{})[str(self.chapter_number)] = dict(body=self.body.toPlainText(), title=self.chapter_title.text(), volume=self.volume.value(), extra=self.extra.text())
        self.recovery.setdefault('chapter_outlines',{})[str(self.chapter_number)] = dict(text=self.outline.toPlainText(),words=self.chapter_outline_words.value(),detail=self.chapter_outline_detail.currentText())
        self.recovery['book_plan'] = self.roadmap.toPlainText()
        self.recovery['project'] = self.project_values()
        directory = self.repo.project_path(self.state.project.project_id)
        file = QSaveFile(str(directory / 'desktop-drafts.json'))
        if not file.open(QIODevice.OpenModeFlag.WriteOnly):
            self.statusBar().showMessage('自动保存失败，请检查数据目录权限'); return
        file.write(json.dumps(self.recovery,ensure_ascii=False).encode('utf-8'))
        if file.commit(): self.update_planning_budget(); self.dirty = False; self.statusBar().showMessage('本地编辑缓存已自动保存（不会定稿或进入正式记忆）')

    def submit(self, action, success=None, settings=None, done=None, message='操作已完成', operation=''):
        if self.job: self.statusBar().showMessage('请等待当前任务完成'); return
        self.stash()
        self.runtime = RuntimeContext('running', self.doc_key, operation)
        self.job = Job(self.repo,settings or self.settings,action,self)
        self.stop_review_button.setVisible(operation=='audit')
        self.job.progress.connect(self.statusBar().showMessage)
        self.job.progress.connect(self.guidance_panel.reason.setText)
        self.update_guidance()
        for i in range(self.tabs.count()): self.tabs.widget(i).setEnabled(False)
        self.projects.setEnabled(False); self.api_button.setEnabled(False)
        self.statusBar().showMessage('正在后台处理，页面仍可切换；请等待任务完成后关闭软件…')
        outcome={'message':message, 'status':'completed'}
        previous_candidates={c.candidate_id for c in self.state.incomplete_chapters.get(self.chapter_number,[])} if self.state else set()
        def completed(result):
            if operation=='creation' and hasattr(result,'creation_tasks'):
                task=result.creation_tasks.get(getattr(self,'creation_running_id',''))
                if task:outcome['status']=task.status;outcome['message']='连续任务已到安全点，工作内容待审阅：'+task.reason
            if operation=='audit' and hasattr(result,'volume_review_runs'):
                runs=[r for r in result.volume_review_runs.values() if r.key==self.runtime.key]
                if runs and runs[-1].status=='stopped':outcome['status']='stopped';outcome['message']='分卷验收已在步骤边界停止，已保存内容保留。'
            try:
                if success: success(result)
                else: self.refresh()
                if hasattr(result,'memory_status') and result.memory_status!='synced' and ('记忆' in message or '定稿' in message):
                    outcome['status']='failed'
                    outcome['message']='正文已保存，记忆整理失败；请按指引处理后重试。'
                    self.show_issue(memory_issue(result),memory=True)
            except Exception:
                outcome['message']='结果显示未完成，请重新打开项目；已保存内容保留。'
                QMessageBox.warning(self,'显示结果失败','结果处理未完成，请重新打开项目。已经保存的内容会保留。')
        self.job.succeeded.connect(completed)
        def failed(error):
            outcome['status']='failed'
            outcome['message']='本次操作失败，已保存内容保留；请查看指引后重试。'
            if self.state:
                if self.runtime.operation=='audit': self.recovery.get('documents',{}).pop(self.runtime.key,None)
                self.refresh()
                if any(c.candidate_id not in previous_candidates for c in self.state.incomplete_chapters.get(self.chapter_number,[])):
                    outcome['message']='生成未完成；已返回的部分正文另存为候选，请在正文审阅中查看。'
            if isinstance(error,ModelError):self.show_issue(explain_error(str(error),error.diagnostic()))
            else:QMessageBox.warning(self,'操作未完成',error)
        self.job.failed.connect(failed)
        def finished():
            self.runtime = RuntimeContext(outcome['status'], self.runtime.key, self.runtime.operation)
            self.stop_review_button.hide()
            self.job.deleteLater(); self.job = None
            for i in range(self.tabs.count()): self.tabs.widget(i).setEnabled(True)
            self.projects.setEnabled(True); self.api_button.setEnabled(True)
            self.update_guidance()
            self.statusBar().showMessage(outcome['message'])
            if done: done()
        self.job.finished.connect(finished); self.job.start()

    def show_issue(self,issue,memory=False):
        dialog=QDialog(self);dialog.setWindowTitle(issue.title);dialog.resize(630,330)
        layout=QVBoxLayout(dialog)
        paragraphs=[issue.title,('已定稿正文已保存，无需重新定稿。' if memory else '已保存的内容保留，本次失败不会覆盖正式版本。'),issue.explanation,'下一步：'+issue.next_step]
        for text in paragraphs:
            label=QLabel(text);label.setWordWrap(True)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse|Qt.TextInteractionFlag.TextSelectableByKeyboard)
            label.setFocusPolicy(Qt.FocusPolicy.StrongFocus);layout.addWidget(label)
        details=QPlainTextEdit(issue.details);details.setReadOnly(True);details.setVisible(False);layout.addWidget(details)
        copy_row=QHBoxLayout();layout.addLayout(copy_row)
        copied=QLabel();copied.setObjectName('muted')
        def copy_all():
            QApplication.clipboard().setText('\n\n'.join(paragraphs+[issue.details]));copied.setText('已复制，可直接粘贴反馈')
        button('复制全部说明',copy_all,copy_row);copy_row.addWidget(copied);copy_row.addStretch()
        row=QHBoxLayout();layout.addLayout(row)
        button('查看详情',lambda:details.setVisible(not details.isVisible()),row)
        if memory:
            def retry():dialog.accept();QTimer.singleShot(0,self.retry_memory)
            button('重试整理记忆',retry,row)
        if issue.settings:
            def settings():dialog.accept();QTimer.singleShot(0,self.api_settings)
            button('打开模型设置',settings,row)
        if memory:
            def review():dialog.accept();self.navigation.setCurrentRow(3)
            button('查看小说记忆',review,row)
        button('稍后处理',dialog.accept,row)
        dialog.exec()

    def sync(self, action):
        if self.job or not self.state: return None
        try: return action(NovelService(self.repo,DemoWriter()))
        except Exception as exc: QMessageBox.warning(self,'无法保存',str(exc)); return None

    def confirm(self, text):
        return QMessageBox.question(self,'请确认',text) == QMessageBox.StandardButton.Yes

    def refresh_projects(self, pid=None):
        self.projects.blockSignals(True); self.projects.clear()
        for p in self.repo.list_projects(): self.projects.addItem(p.title,p.project_id)
        if pid: self.projects.setCurrentIndex(self.projects.findData(pid))
        self.projects.blockSignals(False); self.select_project()

    def create_project(self):
        if self.job: return
        if not self.new_title.text().strip(): self.statusBar().showMessage('请先填写新小说名称'); return
        try:
            self.stash(); state = self.repo.create(Project(title=self.new_title.text()))
            self.new_title.clear(); self.refresh_projects(state.project.project_id)
        except Exception as exc: QMessageBox.warning(self,'无法创建项目',str(exc))

    def ask_project(self):
        if self.job: return
        title,ok=QInputDialog.getText(self,'新建小说','为这个故事起一个名字：')
        if ok: self.new_title.setText(title); self.create_project()

    def select_project(self):
        self.stash(); pid = self.projects.currentData()
        if getattr(self,'creation_panel',None) and self.creation_panel.pid!=pid:self.creation_panel.close()
        self.runtime = RuntimeContext()
        self.state = self.repo.load(pid) if pid else None; self.recovery = {}
        if self.state:
            path = self.repo.project_path(pid) / 'desktop-drafts.json'
            if path.exists():
                try: self.recovery = json.loads(path.read_text(encoding='utf-8'))
                except (ValueError,OSError): self.statusBar().showMessage('编辑缓存无法读取，正式项目仍可使用')
        self.refresh()

    def refresh(self):
        if not self.state: self.tabs.setEnabled(False); self.update_guidance(); return
        self.tabs.setEnabled(True); self.state = self.repo.load(self.state.project.project_id); self.loading = True
        values = self.recovery.get('project', self.state.project.model_dump())
        for key, field in self.project_fields.items():
            field.setValue(values[key]) if isinstance(field,QSpinBox) else field.setText(values[key])
        self.roadmap.blockSignals(True); self.roadmap.setPlainText(self.recovery.get('book_plan',self.state.book_plan.draft or self.state.book_plan.approved)); self.roadmap.blockSignals(False)
        self.roadmap_state.setText(('已有正式规划 · 编辑后请重新确认' if self.state.book_plan.approved else '尚未确认规划 · 旧项目可继续使用原有大纲') + (f' · 第{self.state.planning_review_from}卷起建议复核衔接' if self.state.planning_review_from else ''))
        self.continue_button.setText(self.next_action()[0]); self.overview_hint.setText(self.next_action()[1])
        self.target.setValue(self.state.project.target_chapter_words)
        self.load_document(); self.load_chapter()
        self.memory_pick.blockSignals(True); self.memory_pick.clear()
        for number in sorted(self.state.memories): self.memory_pick.addItem(f'第{number}章 · 正式记忆',(number,False))
        for number in sorted(self.state.memory_candidates): self.memory_pick.addItem(f'第{number}章 · 待处理候选',(number,True))
        self.memory_pick.blockSignals(False); self.load_memory()
        memory_label=StatusReader.read(self.state, runtime=self.runtime).memory
        self.summary.setText(f'{self.state.project.title}  ·  已定稿 {sum(bool(c.final) for c in self.state.chapters.values())} 章  ·  记忆：{memory_label}')
        self.loading = False
        self.update_planning_budget()
        self.refresh_chapter_list()
        self.update_guidance()

    def change_document(self):
        if self.loading: return
        self.stash(); self.load_document(); self.update_guidance()

    def load_document(self):
        if not self.state: return
        kind = self.kind.currentData(); self.doc_key = kind if kind in ('settings','main') else f'{kind}:{self.doc_index.value()}'
        doc = self.state.documents.get(self.doc_key)
        draft=self.recovery.get('documents',{}).get(self.doc_key,(doc.draft or doc.approved) if doc else '')
        if kind=='outline':draft=self.recovery.get('chapter_outlines',{}).get(str(self.doc_index.value()),{}).get('text',draft)
        self.document.blockSignals(True); self.document.setPlainText(draft); self.document.blockSignals(False)
        preference=self.state.outline_preferences.get(self.doc_key,OutlinePreferences.for_kind(kind)).model_dump()
        preference.update(self.recovery.get('outline_preferences',{}).get(self.doc_key,{}))
        for field in [self.outline_words,self.outline_detail,self.idea]: field.blockSignals(True)
        self.outline_words.setValue(preference['target_words']); self.outline_detail.setCurrentText(preference['detail']); self.idea.setText(preference.get('request',''))
        for field in [self.outline_words,self.outline_detail,self.idea]: field.blockSignals(False)
        self.outline_options.setVisible(kind!='settings'); self.doc_index.setVisible(kind in ('volume','outline')); self.index_label.setVisible(kind in ('volume','outline'))
        hints={'settings':'基础设定包含世界观、规则与人物，使用 JSON 编辑，请保留结构。', 'main':'只规划主线、人物成长与关键转折。具体情节留给分卷和章节。', 'volume':'规划本卷的目标、冲突与阶段结局。逐场细节留给章节。', 'outline':'明确本章事件、冲突与悬念，为正文创作提供依据。'}
        self.scope_hint.setText(hints[kind]+'\n\n目标字数为生成参考，较短输出不能保证不会超时。' if kind!='settings' else hints[kind])
        self.audit_button.setVisible(kind=='volume'); self.planning_report.setVisible(kind=='volume')
        self.planning_report.setPlainText(('上次审阅记录（仅针对检查时的候选与资料，修改后需重新检查）：\n'+self.state.planning_reviews[self.doc_key]) if self.doc_key in self.state.planning_reviews else '尚未检查：展开分卷后，可检查与其他正式分卷及全书规划的衔接。')
        self.document_heading.setText(self.kind.currentText()+(' · 已有正式版本' if doc and doc.approved else ' · 候选待审阅'))
        self.document_count.setText(f'{len("".join(self.document.toPlainText().split()))} 字符')
        self.update_planning_budget()

    def change_chapter(self): self.stash(); self.load_chapter(); self.update_guidance()

    def load_chapter(self):
        if not self.state: return
        self.loading = True; self.chapter_number = self.number.value(); chapter = self.state.chapters.get(self.chapter_number)
        draft = self.recovery.get('chapters',{}).get(str(self.chapter_number),{})
        self.body.setPlainText(draft.get('body',(chapter.draft or chapter.final) if chapter else ''))
        self.chapter_title.setText(draft.get('title',chapter.title if chapter else ''))
        self.volume.setValue(draft.get('volume',chapter.volume if chapter else 1)); self.extra.setText(draft.get('extra',''))
        outline = self.state.documents.get(f'outline:{self.chapter_number}')
        cached=self.recovery.get('chapter_outlines',{}).get(str(self.chapter_number),{})
        prefs=self.state.outline_preferences.get(f'outline:{self.chapter_number}',OutlinePreferences.for_kind('outline'))
        self.outline.setPlainText(cached.get('text',(outline.draft or outline.approved) if outline else ''))
        self.chapter_outline_words.setValue(cached.get('words',prefs.target_words)); self.chapter_outline_detail.setCurrentText(cached.get('detail',prefs.detail))
        previous=self.state.memories.get(self.chapter_number-1)
        volume_doc=self.state.documents.get(f'volume:{self.volume.value()}')
        ending=self.state.chapters.get(self.chapter_number-1)
        self.chapter_context.setPlainText('本卷目标：\n'+(volume_doc.approved[:900] if volume_doc else '请先确认当前分卷大纲')+'\n\n前章摘要：\n'+(previous.data.summary if previous else '暂无已同步摘要')+'\n\n前章结尾：\n'+(ending.final[-500:] if ending else '这是故事的开端。')+'\n\n计划目标：'+self.state.chapter_goals.get(self.chapter_number,''))
        if self.state.memory_status!='synced': text='正文已保存，记忆整理未完成。请重试整理记忆，完成前暂停 AI 生成。'+self.state.memory_error
        elif chapter and chapter.final: text='本章已定稿，记忆已同步。可以开始下一章；修改正文后需再次确认定稿。'
        elif chapter and chapter.draft: text='正文草稿 · 已保存。审阅满意后确认定稿。'
        elif outline and outline.approved: text='本章大纲已确认，可以生成正文。'
        else: text='先确定本章目标，再生成大纲。满意后确认大纲并生成正文。'
        self.update_chapter_guidance()
        self.partial_pick.blockSignals(True);self.partial_pick.clear()
        for item in self.state.incomplete_chapters.get(self.chapter_number,[]):self.partial_pick.addItem(f'{item.created_at[:19]} · 未完成',item.candidate_id)
        self.partial_pick.setCurrentIndex(self.partial_pick.count()-1);self.partial_pick.blockSignals(False)
        self.partial_box.setVisible(self.partial_pick.count()>0);self.load_partial()
        self.loading = False
        self.update_guidance()

    def load_partial(self):
        if not self.state:return
        item=next((c for c in self.state.incomplete_chapters.get(self.chapter_number,[]) if c.candidate_id==self.partial_pick.currentData()),None)
        self.partial_text.setPlainText(item.text if item else '')
        self.partial_hint.setPlainText('这是未完成的正文片段。采用前请确认，采用后仍需补全和审阅；正式正文及记忆保持保留。\n'+(item.diagnostic.get('details','') if item else ''))

    def adopt_partial(self):
        if not self.state or not self.partial_pick.currentData():return
        if not self.confirm('将此未完成片段放入正文草稿？现有草稿会被替换，请先确认已保存；正式正文保持保留。'):return
        result=self.sync(lambda s:s.adopt_incomplete(self.state.project.project_id,self.state.version,self.chapter_number,self.partial_pick.currentData()))
        if result:
            self.recovery.get('chapters',{}).pop(str(self.chapter_number),None);self.state=result;self.refresh();self.chapter_steps.setCurrentIndex(1)
            self.dirty=True;self.stash();self.statusBar().showMessage('已采用为待补全草稿，请编辑补全后再定稿。')

    def update_chapter_guidance(self):
        if not self.state:return
        result = self.guidance(chapter=True)
        actions = {a.id:a for a in result.actions}
        failed = not result.snapshot.facts['memory_ready']
        missing = bool(result.snapshot.facts['missing'])
        self.chapter_status.setText('下一步：' + result.primary.label + '：' + result.reason + ('\n' + memory_issue(self.state).next_step if failed else ''))
        self.chapter_retry.setVisible(failed); self.chapter_details.setVisible(failed)
        self.chapter_settings.setVisible(failed and memory_issue(self.state).settings)
        self.chapter_prerequisite.setVisible(missing)
        self.chapter_go_plan.setVisible(not result.snapshot.facts['approved'] and not failed and not missing)
        for widget, key in [(self.generate_body_button,'generate_body'), (self.generate_outline_button,'generate_outline')]:
            widget.setEnabled(actions[key].enabled); widget.setToolTip(actions[key].reason)
        self.accept_generate_button.setEnabled(actions['generate_body'].enabled or
            (actions['generate_outline'].enabled and actions['approve_outline'].enabled and result.snapshot.facts['previous_ready']))

    def refresh_chapter_list(self):
        self.chapter_list.blockSignals(True); self.chapter_list.clear()
        selected=-1
        for index,(n,c) in enumerate(sorted(self.state.chapters.items())):
            doc=self.state.documents.get(f'outline:{n}')
            pending=self.state.pending_from
            snapshot = StatusReader.read(self.state, Selection('chapter', number=n, volume=c.volume), self.runtime)
            label = snapshot.content + ('·有未采用修改' if snapshot.modified else '')
            if c.final and not snapshot.facts['memory_ready']: label += '·记忆待更新'
            self.chapter_list.addItem(f'第{c.volume}卷 · 第{n}章\n{c.title or "未命名"} · {label}')
            self.chapter_list.item(index).setData(Qt.ItemDataRole.UserRole,n)
            if n==self.chapter_number: selected=index
        self.chapter_list.setCurrentRow(selected); self.chapter_list.blockSignals(False)
        n=1
        while n in self.state.chapters and self.state.chapters[n].final: n+=1
        self.next_button.setText(f'继续第{n}章' if n in self.state.chapters else f'开始第{n}章')

    def choose_chapter(self,index):
        if self.loading or index<0 or self.job: return
        self.stash(); self.number.setValue(self.chapter_list.item(index).data(Qt.ItemDataRole.UserRole)); self.load_chapter()
        self.chapter_steps.setCurrentIndex(1 if self.body.toPlainText() else 0)

    def begin_next(self):
        if not self.state or self.job:return
        self.stash()
        result=self.sync(lambda s:s.begin_chapter(self.state.project.project_id,self.state.version,self.volume.value()))
        if result:
            self.state,n=result; self.number.setValue(n); self.refresh(); self.chapter_steps.setCurrentIndex(0)

    def plan_next_volume(self):
        if not self.state or self.job:return
        self.stash();self.navigation.setCurrentRow(1);self.planning_tabs.setCurrentIndex(0)
        self.kind.setCurrentIndex(self.kind.findData('volume'));self.doc_index.setValue(self.volume.value()+1)
        self.statusBar().showMessage('先生成并确认下一卷大纲；回到章节页后，将分卷改为新卷号，再开始下一章。')

    def propose_plan(self):
        if not self.state:return
        pid,version,volume,count=self.state.project.project_id,self.state.version,self.volume.value(),self.plan_count.value()
        self.submit(lambda s:s.propose_chapters(pid,version,volume,count),message='章节清单建议已生成，请审阅确认。')

    def review_plan(self):
        if not self.state or self.job:return
        volume=self.volume.value(); plan=self.state.volume_plan_candidates.get(volume)
        if not plan: self.statusBar().showMessage('请先生成本卷章节清单建议');return
        dialog=QDialog(self);dialog.resize(700,500);dialog.setWindowTitle('审阅章节清单 · 确认后建立待创作章节')
        layout=QVBoxLayout(dialog);layout.addWidget(QLabel('可调整名称与目标；编号必须连续，已有章节不会被覆盖。'))
        editor=QPlainTextEdit(plan.model_dump_json(indent=2));layout.addWidget(editor)
        controls=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel);layout.addWidget(controls)
        controls.accepted.connect(dialog.accept);controls.rejected.connect(dialog.reject)
        if dialog.exec()==QDialog.DialogCode.Accepted:
            result=self.sync(lambda s:s.accept_chapters(self.state.project.project_id,self.state.version,volume,editor.toPlainText()))
            if result:self.state=result;self.refresh()

    def generate_chapter_outline(self):
        self.stash()
        if not self.save_chapter():return
        pid,version,n=self.state.project.project_id,self.state.version,self.chapter_number
        goal,words,detail=self.extra.text(),self.chapter_outline_words.value(),self.chapter_outline_detail.currentText()
        def success(result):
            self.recovery.get('chapter_outlines',{}).pop(str(n),None);self.recovery.get('documents',{}).pop(f'outline:{n}',None)
            self.state=result;self.refresh();self.chapter_steps.setCurrentIndex(0);self.dirty=True;self.stash()
        self.submit(lambda s:s.generate_document(pid,version,f'outline:{n}',goal,words,detail),success,message='本章大纲已生成并保存为候选，请审阅。')

    def save_chapter_outline(self):
        self.stash()
        if not self.save_chapter():return
        result=self.sync(lambda s:s.save_document(self.state.project.project_id,self.state.version,f'outline:{self.chapter_number}',self.outline.toPlainText()))
        if result:self.state=result;self.refresh()

    def accept_outline_generate(self):
        if not self.state or not self.outline.toPlainText().strip():self.statusBar().showMessage('请先生成或填写本章大纲');return
        if not self.confirm('确认采用当前大纲并生成正文草稿？已有正文和正式版本会保留。'):return
        self.stash();text=self.outline.toPlainText()
        if not self.save_chapter():return
        result=self.sync(lambda s:s.save_document(self.state.project.project_id,self.state.version,f'outline:{self.chapter_number}',text,True))
        if result:self.state=result;self.generate_chapter()

    def project_values(self): return {key: field.value() if isinstance(field,QSpinBox) else field.text() for key,field in self.project_fields.items()}
    def save_project(self):
        if self.state:
            result = self.sync(lambda s:s.update_project(self.state.project.project_id,self.state.version,self.project_values()))
            if result: self.recovery.pop('project',None); self.state=result; self.refresh_projects(result.project.project_id)

    def save_document(self, approve=False):
        if not self.state or (approve and not self.confirm('确认将当前文档设为正式版本？')): return
        self.stash()
        reason=''
        if approve and self.doc_key.startswith('volume:') and report_state(self.state,self.doc_key,self.document.toPlainText())!='未发现明显问题':
            reason,ok=QInputDialog.getText(self,'人工采用','检查未形成当前有效的无问题结论；请输入人工采用理由：')
            if not ok or not reason.strip():return
        result = self.sync(lambda s:s.approve_volume(self.state.project.project_id,self.state.version,self.doc_key,self.document.toPlainText(),reason) if approve and self.doc_key.startswith('volume:') else s.save_document(self.state.project.project_id,self.state.version,self.doc_key,self.document.toPlainText(),approve))
        if result:
            if self.doc_key==f'outline:{self.chapter_number}':self.outline.setPlainText(self.document.toPlainText())
            self.recovery.get('documents',{}).pop(self.doc_key,None); self.state=result; self.dirty=True; self.stash(); self.refresh()

    def generate_document(self):
        if not self.state: return
        pid, version, key, idea = self.state.project.project_id,self.state.version,self.doc_key,self.idea.text()
        words,detail=self.outline_words.value(),self.outline_detail.currentText()
        def success(result):
            self.recovery.get('documents',{}).pop(key,None)
            if key.startswith('outline:'):self.recovery.get('chapter_outlines',{}).pop(key.split(':')[1],None)
            self.state=result; self.refresh(); self.dirty=True; self.stash()
        review_mode=self.auto_review.currentIndex();self.review_stop.clear()
        async def action(service):
            result=await service.generate_document(pid,version,key,idea,words,detail)
            if key.startswith('volume:') and review_mode!=2:
                result=await service.review_volume(pid,result.version,key,result.documents[key].draft,0 if review_mode==1 else 2,lambda message:self.job.progress.emit(message),self.review_stop.is_set)
            return result
        self.submit(action,success,message='候选已保存；请查看检查结果并人工确认。',operation='audit' if key.startswith('volume:') and review_mode!=2 else '')

    def save_chapter(self):
        if not self.state: return None
        self.stash()
        result = self.sync(lambda s:s.save_chapter(self.state.project.project_id,self.state.version,self.chapter_number,self.chapter_title.text(),self.volume.value(),self.body.toPlainText()))
        if result: self.state=result; self.recovery.get('chapters',{}).pop(str(self.chapter_number),None); self.refresh(); self.dirty=True; self.stash()
        return result

    def generate_chapter(self):
        if not self.save_chapter(): return
        pid, version, n, extra, target = self.state.project.project_id,self.state.version,self.chapter_number,self.extra.text(),self.target.value()
        def success(result): self.recovery.get('chapters',{}).pop(str(n),None); self.state=result; self.refresh(); self.chapter_steps.setCurrentIndex(1); self.dirty=True; self.stash()
        self.submit(lambda s:s.generate_chapter(pid,version,n,extra,target),success,message='正文草稿已生成并保存，请审阅。')

    def finalize(self):
        if not self.confirm('确认定稿当前正文并自动更新记忆？'): return
        if not self.save_chapter(): return
        pid,version,n=self.state.project.project_id,self.state.version,self.chapter_number
        self.submit(lambda s:s.finalize(pid,version,n),message='本章已定稿，记忆已同步，可以开始下一章。', operation='memory')

    def rewrite(self):
        if not self.state: return
        cursor=self.body.textCursor(); original=self.body.toPlainText()
        if not cursor.hasSelection(): self.statusBar().showMessage('请先选择正文中的段落'); return
        # Qt 的位置是 UTF-16 单位，转换为 Python 字符索引。
        prefix=original.encode('utf-16-le')[:cursor.selectionStart()*2].decode('utf-16-le')
        selected=cursor.selectedText().replace('\u2029','\n'); start=len(prefix); end=start+len(selected)
        pid,version,n,request=self.state.project.project_id,self.state.version,self.chapter_number,self.rewrite_instruction.text()
        def success(text):
            dialog=QDialog(self); dialog.setWindowTitle('审阅段落修改建议'); dialog.resize(650,400)
            layout=QVBoxLayout(dialog); editor=QPlainTextEdit(text); layout.addWidget(editor)
            buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel); layout.addWidget(buttons)
            buttons.accepted.connect(dialog.accept); buttons.rejected.connect(dialog.reject)
            if dialog.exec()==QDialog.DialogCode.Accepted:
                self.body.setPlainText(NovelService.apply_rewrite(self.body.toPlainText(),original,start,end,editor.toPlainText()))
        self.submit(lambda s:s.rewrite(pid,version,n,original,start,end,request),success,message='修改建议已生成，应用后请保存草稿。')

    def load_memory(self):
        if not self.state or not self.memory_pick.currentData(): self.memory_text.clear(); return
        n,candidate=self.memory_pick.currentData(); data=self.state.memory_candidates[n] if candidate else self.state.memories[n].data
        self.memory_text.setPlainText(data.model_dump_json(indent=2))

    def save_memory(self):
        if not self.state or not self.memory_pick.currentData(): return
        n,candidate=self.memory_pick.currentData()
        result=self.sync(lambda s:s.edit_memory(self.state.project.project_id,self.state.version,n,self.memory_text.toPlainText(),candidate))
        if result: self.state=result; self.refresh()

    def retry_memory(self):
        if self.state:self.submit(lambda s:s.retry_memory(self.state.project.project_id),message='记忆已同步，可以继续创作。', operation='memory')

    def search(self):
        if self.state:
            hits=NovelService(self.repo,DemoWriter()).history(self.state.project.project_id,self.query.text())
            self.history.setPlainText('\n\n'.join(f'第{x["chapter"]}章：{x["text"]}' for x in hits) or '没有匹配的正式章节')

    def export(self):
        if not self.state: return
        path,_=QFileDialog.getSaveFileName(self,'导出正式章节','novel.md','Markdown (*.md)')
        if path:
            try: Path(path).write_text(self.repo.export(self.state.project.project_id),encoding='utf-8')
            except OSError: QMessageBox.warning(self,'导出失败','请检查保存位置的权限')

    def api_settings(self):
        if not self.job: ApiDialog(self).exec()

    def closeEvent(self,event):
        if self.job:
            if self.runtime.operation=='creation' and getattr(self,'creation_panel',None):self.creation_panel.control('pause')
            self.statusBar().showMessage('后台任务尚未结束，请等待后再关闭，避免丢失生成结果'); event.ignore(); return
        self.stash()
        if self.dirty:
            QMessageBox.warning(self,'尚未保存','编辑缓存写入失败，请检查数据目录权限后再关闭。'); event.ignore(); return
        event.accept()


def main():
    root=Path(sys.executable).parent if getattr(sys,'frozen',False) else Path(__file__).resolve().parents[1]
    load_dotenv(root / '.env')
    (root/'logs').mkdir(exist_ok=True)
    logging.basicConfig(filename=root/'logs/desktop.log',level=logging.WARNING,format='%(asctime)s %(levelname)s %(message)s')
    application=QApplication(sys.argv); application.setApplicationName(APP_NAME)
    directory=Path(os.getenv('NOVEL_DATA_DIR','projects'))
    repo=Repository(directory if directory.is_absolute() else root/directory)
    try:
        repo.acquire_instance(); window=Window(repo,SettingsStore(root)); window.show()
        application.aboutToQuit.connect(repo.close)
        if '--smoke-test' in sys.argv:
            def verified():
                path=root/'.desktop'; path.mkdir(exist_ok=True)
                (path/'smoke-test.json').write_text(json.dumps({'status':'ok','title':window.windowTitle(),'tabs':window.tabs.count()}),encoding='utf-8')
                application.quit()
            QTimer.singleShot(500,verified)
        code=application.exec()
    except Exception as exc:
        logging.error('desktop startup failed: %s',type(exc).__name__)
        QMessageBox.critical(None,'拾光无法启动','请检查数据目录是否被另一个拾光实例占用，或系统凭据库是否可用。')
        code=1
    finally: repo.close()
    sys.exit(code)


if __name__=='__main__': main()
