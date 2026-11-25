"""Task-specific planning inputs. Omit whole optional records, never slice story text."""
import re
from memory.context import encode
from memory.budget import request_cost, input_budget, ensure_budget
from models.domain import Settings


def volume_digest(text):
    sections = re.split(r'(?m)(?=^## )',text)
    kept, omitted = [], []
    for section in sections:
        heading = section.split('\n',1)[0].removeprefix('## ').strip()
        if heading in ('主要冲突','冲突','冲突（conflicts）'):
            omitted.append(heading)
        else: kept.append(section)
    return ''.join(kept).strip(), omitted


def build_planning_context(state, task='roadmap', extra=None, *, validate=True):
    settings_doc = state.documents.get('settings')
    settings = Settings.model_validate_json(settings_doc.approved).model_dump() if settings_doc and settings_doc.approved else {}
    if settings:
        settings['characters']=[{'character_id':c['character_id'],'name':c['name'],'relationships':c['relationships']} for c in settings['characters']]
    parents, omitted = {}, {}
    for key,doc in sorted(state.documents.items()):
        if not doc.approved: continue
        if key=='main': parents[key]=doc.approved
        elif key.startswith('volume:'):
            parents[key], missing = volume_digest(doc.approved)
            if missing: omitted[key]=missing
    people={}
    for _,record in sorted(state.memories.items()):
        people.update({c.character_id:c.model_dump() for c in record.data.characters})
    data=dict(project={k:getattr(state.project,k) for k in ('title','genre','description','target_readers','narrative_perspective','writing_style','target_total_words')},
              settings=settings,parents=parents,roadmap=state.book_plan.approved,
              character_states=list(people.values()),history=[],
              coverage=dict(character_scope='人物仅提供标识与最新已同步状态，完整性格能力未附；并非完整设定审查。',
                            volume_sections_omitted=omitted,
                            history_scope='历史摘要按剩余预算加入完整记录，另留 5% 或至少 256 tokens 余量；不截断。',
                            history_total=len(state.memories),history_included=[],
                            facts='大纲是计划，已同步记忆是事实。' + ('记忆未同步，事实资料不完整。' if state.memory_status!='synced' else '')))
    data.update(extra or {})
    # Identical current approved/candidate text has no value as a second copy.
    key=data.get('key')
    current=state.documents.get(key)
    if current and 'candidate' in data and data['candidate']==current.approved:
        data['parents'].pop(key,None)
    optional_limit=max(0,input_budget()-max(256,input_budget()//20))
    for n,record in sorted(state.memories.items(),reverse=True):
        item=dict(number=n,summary=record.data.summary)
        data['history'].append(item);data['coverage']['history_included'].append(n)
        if request_cost(task,encode(data))>optional_limit:
            data['history'].pop();data['coverage']['history_included'].pop()
    if validate: ensure_budget(task,encode(data))
    return data
