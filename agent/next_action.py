"""Deterministic recommendations, with no I/O or model calls."""
from models.guidance import ActionDecision, GuidanceResult

class NextActionResolver:
    @staticmethod
    def resolve(s):
        f = s.facts
        actions = []
        def add(id, label, reasons=(), target=''):
            reasons = [r for r in reasons if r]
            a = ActionDecision(id, label, not reasons, '；'.join(reasons), target)
            actions.append(a)
            return a
        if not f:
            a = add('create_project', '创建小说')
            return GuidanceResult(s, a, '先创建或打开小说项目。', tuple(actions))
        busy = '请等待当前任务结束' if s.task in ('running','pausing','queued') else ''
        missing = '需先确认：' + '、'.join(f['missing']) if f['missing'] else ''
        memory = '' if f['memory_ready'] else '正文已保存，记忆尚未同步；无需重新定稿。'
        recover = add('open_memory' if f['conflicts'] else 'retry_memory', '处理记忆冲突' if f['conflicts'] else '恢复记忆同步', [busy, '当前记忆无需恢复' if f['memory_ready'] else ''])
        open_target = add('open_target', '继续：' + s.label)
        if s.selection.kind == 'chapter':
            volume_changed = '分卷编号已修改，请先保存章节信息' if f['volume_changed'] else ''
            common = [busy, missing, memory, volume_changed]
            generate_outline = add('generate_outline', '生成本章大纲', common)
            approve = add('approve_outline', '确认本章大纲', [busy, '' if f['outline'].strip() else '请先填写本章大纲'])
            body = add('generate_body', '生成正文', common + ['' if f['approved'] else '请先确认本章大纲', '' if f['previous_ready'] else '请先按顺序定稿前章'])
            finalize = add('finalize', '审阅并确认定稿', [busy, missing, volume_changed, '' if f['approved'] else '请先确认本章大纲', '' if f['previous_ready'] else '请先按顺序定稿前章', '请先编辑补全未完成草稿' if s.incomplete else '', '' if f['text'].strip() else '正文不能为空'])
            edit = add('edit_body', '编辑补全正文')
            next_chapter = add('begin_next', '继续下一章', [busy, missing, memory])
            chosen = next_chapter if f['final_unchanged'] else edit if s.incomplete else finalize if f['text'].strip() else body if f['approved'] else approve if f['outline'].strip() else generate_outline
        else:
            generate = add('generate_document', '生成当前大纲', [busy, missing, memory if s.selection.key.startswith('outline:') else ''])
            approve = add('approve_document', '审阅并确认采用', [busy, '' if f['text'].strip() else '请先填写候选内容'])
            audit = add('audit_volume', '检查当前分卷衔接', [busy, '' if s.selection.key.startswith('volume:') else '仅适用于分卷大纲', '' if f['text'].strip() else '请先填写分卷候选'])
            add('edit_document', '编辑候选')
            add('review_plan', '审阅章节清单', [busy, '' if f['chapter_plan'] and s.selection.key.startswith('volume:') else '当前卷没有待采用章节清单'])
            add('open_chapters', '进入章节写作', [missing, '' if f['approved'] else '请先确认当前大纲'])
            chosen = audit if s.selection.key.startswith('volume:') and f['text'].strip() and s.review in ('未检查','需重新检查','检查失败','检查结果已过期','上次验收已中断','已停止，待重新检查','资料不足','存在待处理问题') else approve if f['text'].strip() else generate
            details = add('show_volume_review', '查看问题与检查依据', [busy, '' if s.selection.key.startswith('volume:') else '仅适用于分卷大纲'])
            if s.content == '正式' and not s.modified:
                if s.selection.key in ('settings','main','book_plan'):
                    target = {'settings':'main','main':'book_plan','book_plan':f'volume:{s.selection.volume}'}[s.selection.key]
                    chosen = add('open_prerequisite', '继续下一层规划', target=target)
                else: chosen = next(a for a in actions if a.id=='open_chapters')
            if s.review in ('资料不足','存在待处理问题','问题已人工处理，待确认'): chosen = details
        if memory and (f['overview'] or s.selection.kind == 'chapter'): chosen = recover
        elif f['missing']: chosen = add('open_prerequisite', '去确认上级资料', target=f['missing'][0])
        elif f['overview']: chosen = open_target
        if f.get('creation_pending') and (f['overview'] or s.selection.kind=='chapter'):
            chosen=add('open_creation_tasks','查看连续任务与工作版本')
        if busy: chosen = add('wait', '正在处理，请稍候', [busy])
        reasons = {
            'retry_memory':'正文已保存，记忆尚未就绪；恢复同步后再继续 AI 创作。',
            'open_memory':'记忆候选存在冲突，请先人工处理后重试同步。',
            'generate_outline':'本章尚无正式大纲，先规划章节目标和事件。',
            'approve_outline':'本章已有大纲候选，需人工确认后才能供正文生成使用。',
            'generate_body':'必要正式大纲、前章定稿和记忆条件已具备，可以生成正文草稿。',
            'finalize':'当前已有正文草稿，审阅满意后确认定稿并更新记忆。',
            'edit_body':'此草稿来自未完成输出，请先补全，不能直接定稿。',
            'begin_next':'当前正文与正式版本一致且记忆就绪，可以继续下一章。',
            'audit_volume':'当前分卷候选尚需检查衔接；检查结果仍由作者判断。',
            'approve_document':'当前已有候选内容，审阅后可人工确认采用。',
            'generate_document':'当前内容尚未创建，可生成候选，也可直接手工填写。',
            'open_target':'继续当前创作对象；已有章节不强制补建全书分卷规划。',
            'open_prerequisite':'转到对应资料，检查并确认后继续当前创作。',
            'open_creation_tasks':f.get('creation_reason','工作内容待审阅，不等于正式定稿。'),
            'open_chapters':'当前大纲已确认，可前往章节写作。',
            'show_volume_review':'当前检查状态：'+s.review+'。请查看问题、资料覆盖和依据，处理后重新检查或说明理由后人工采用。',
        }
        reason = chosen.reason or reasons.get(chosen.id, '可继续当前操作。')
        if s.task == 'failed': reason = '上次操作失败，已保存内容保留。' + reason
        return GuidanceResult(s, chosen, reason, tuple(actions))
