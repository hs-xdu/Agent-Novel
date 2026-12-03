"""Read-only projection of existing version-one projects."""
from models.domain import Document
from models.guidance import Selection, RuntimeContext, EditorContext, StatusSnapshot


def memory_rebuild_from(state):
    return next((n for n, c in sorted(state.chapters.items()) if c.final and
                 (n not in state.memories or state.memories[n].revision != c.revision)), None)


def memory_state(state, runtime):
    if runtime.status == 'running' and runtime.operation == 'memory': return '同步中'
    if state.memory_status == 'failed': return '同步失败'
    if state.memory_status == 'updating':
        return '同步中' if runtime.status == 'running' else '未同步（上次操作已中断）'
    if state.memory_status == 'pending': return '未同步'
    if memory_rebuild_from(state) is not None: return '需要重建'
    return '已同步' if any(c.final for c in state.chapters.values()) else '暂无需同步'


class StatusReader:
    @staticmethod
    def read(state, selection=Selection(), runtime=RuntimeContext(), editor=EditorContext()):
        if state is None:
            return StatusSnapshot('', selection, '尚未选择小说', '未创建', '不适用', '暂无需同步', runtime.status)
        original = selection.kind
        if original == 'overview':
            key = next((k for k in ('settings', 'main') if not state.documents.get(k, Document()).approved), '')
            if key: selection = Selection('document', key)
            elif state.chapters:
                n = 1
                while n in state.chapters and state.chapters[n].final: n += 1
                c = state.chapters.get(n)
                selection = Selection('chapter', number=n, volume=c.volume if c else state.chapters[max(state.chapters)].volume)
            elif not state.book_plan.approved: selection = Selection('document', 'book_plan')
            else: selection = Selection('document', f'volume:{selection.volume}')
        if selection.key.startswith('outline:'):
            selection = Selection(selection.kind, selection.key, int(selection.key.split(':')[1]), selection.volume)
        n = selection.number
        c = state.chapters.get(n)
        key = selection.key if selection.kind == 'document' else f'outline:{n}'
        doc = state.book_plan if key == 'book_plan' else state.documents.get(key, Document())
        draft = editor.text if editor.text is not None else ((c.draft if c else '') if selection.kind == 'chapter' else doc.draft)
        formal = (c.final if c else '') if selection.kind == 'chapter' else doc.approved
        saved = (c.draft if c else '') if selection.kind == 'chapter' else doc.draft
        if editor.text is None and formal and not saved:
            draft = formal
            saved = formal
        outline = editor.outline if editor.outline is not None else doc.draft
        memory = memory_state(state, runtime)
        ready_memory = memory in ('已同步', '暂无需同步')
        volume = selection.volume
        required = []
        if selection.kind == 'chapter' or key.startswith('outline:'):
            volume = c.volume if c else volume
            required = ['settings', 'main', f'volume:{volume}']
        elif key == 'main': required = ['settings']
        elif key.startswith('volume:'): required = ['settings', 'main']
        elif key == 'book_plan': required = ['main']
        missing = [k for k in required if not state.documents.get(k, Document()).approved]
        review = '不适用'
        if key.startswith('volume:') and selection.kind == 'document':
            review = '已有报告待人工判断（历史依据无法核实）' if key in state.planning_reviews else '未检查'
            if draft != saved or (state.planning_review_from and int(key.split(':')[1]) >= state.planning_review_from): review = '需重新检查'
            if runtime.key == key and runtime.operation == 'audit':
                if runtime.status == 'running': review = '检查中'
                elif runtime.status == 'failed': review = '检查失败'
        if key.startswith('volume:') and selection.kind == 'document' and key in state.current_volume_reports:
            from agent.review_policy import report_state
            review = report_state(state,key,draft)
        runs=[r for r in state.volume_review_runs.values() if r.key==key]
        if runs and selection.kind=='document':
            latest=runs[-1]
            if latest.status=='failed': review='检查失败'
            elif latest.status=='stopped': review='已停止，待重新检查'
            elif latest.status=='running': review='检查中' if runtime.status=='running' else '上次验收已中断'
        labels = {'settings':'基础设定', 'main':'全书大纲', 'book_plan':'全书分卷规划'}
        label = f'第{volume}卷 · 第{n}章' if selection.kind == 'chapter' else labels.get(key, key.replace('volume:', '分卷大纲 · 第').replace('outline:', '章节大纲 · 第'))
        pending_tasks=[t for t in state.creation_tasks.values() if t.status!='cancelled' and len(t.adopted)<t.spec.count]
        working=pending_tasks[-1] if pending_tasks else None
        warnings = []
        if state.review_from: warnings.append(f'第{state.review_from}章起需要复核')
        if state.planning_review_from: warnings.append(f'第{state.planning_review_from}卷起建议复核衔接')
        return StatusSnapshot(state.version, selection, label,
            '正式' if formal else ('草稿' if selection.kind == 'chapter' and draft.strip() else '候选' if draft.strip() else '未创建'),
            review, memory, runtime.status, bool(draft != formal and formal) or draft != saved,
            bool(c and c.draft_incomplete and draft == c.draft),
            dict(creation_pending=bool(working),creation_reason=(f'连续任务：{dict(queued='待执行',running='运行中',pausing='正在暂停',paused='已暂停',completed='工作完成待采用',failed='失败',cancelled='已终止').get(working.status,working.status)}；工作完成 {len(working.completed)}/{working.spec.count} 章，正式采用 {len(working.adopted)} 章。'+working.reason) if working else '',overview=original == 'overview', missing=missing, text=draft, outline=outline,
                 approved=bool(doc.approved), memory_ready=ready_memory,
                 previous_ready=all(i in state.chapters and state.chapters[i].final for i in range(1, n)),
                 conflicts=any(m.conflicts for m in state.memory_candidates.values()),
                 volume_changed=bool(selection.kind == 'chapter' and c and selection.volume != c.volume),
                 chapter_exists=c is not None, final_unchanged=bool(formal and draft == formal),
                 chapter_plan=volume in state.volume_plan_candidates), tuple(warnings))
