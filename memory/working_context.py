"""Explicit branch view. No temporary writes to final/approved fields."""
from models.domain import Settings
from agent.review_policy import fingerprint
from memory.context import encode
from memory.budget import request_cost,input_budget

def task_dependencies(state,task):
    spec=task.spec
    data={k:state.documents[k].approved if k in state.documents else '' for k in ('settings','main',f'volume:{spec.volume}')}
    from prompts import SYSTEM,TASKS
    data['prompt_versions']=[SYSTEM,{k:v for k,v in TASKS.items() if k.startswith('working_')}]
    data['memory_status']=[state.memory_status,state.pending_from]
    data['promoted_prefix_valid']=all(n in state.chapters and n in state.memories and state.chapters[n].final==task.versions[task.active[n]].text and state.memories[n].revision==state.chapters[n].revision and state.memories[n].data.model_dump()==task.memories[n]['data'] for n in task.adopted)
    data['prefix']={str(n):dict(body=c.final,revision=c.revision,memory=state.memories[n].model_dump() if n in state.memories else None) for n,c in state.chapters.items() if n<spec.start}
    return {k:fingerprint(v) for k,v in data.items()}

def working_context(state,task,number):
    from agent.status_reader import memory_rebuild_from
    if state.memory_status!='synced' or memory_rebuild_from(state) is not None:raise ValueError('正式记忆未同步，请先恢复正式记忆')
    records=[];previous=''
    for n in range(1,number):
        if n>=task.spec.start:
            if n not in task.completed or n not in task.memories:raise ValueError('前章工作记忆未就绪')
            version=task.versions[task.active[n]];record=task.memories[n]
            if record['body_hash']!=version.fingerprint:raise ValueError('工作正文与记忆不匹配')
            records.append(dict(number=n,version_id=version.id,memory=record['data']))
            previous=version.text
        else:
            chapter=state.chapters.get(n);record=state.memories.get(n)
            if not chapter or not chapter.final or not record or record.revision!=chapter.revision:raise ValueError('正式前文或记忆尚未就绪')
            records.append(dict(number=n,version_id=f'formal:{n}:{chapter.revision}',memory=record.data.model_dump()));previous=chapter.final
    data=dict(number=number,settings=Settings.model_validate_json(state.documents['settings'].approved).model_dump(),
        main=state.documents['main'].approved,volume=state.documents[f'volume:{task.spec.volume}'].approved,
        advice=task.spec.advice,chapter_advice=task.spec.chapter_advice.get(number,''),target_words=task.spec.target_words,
        memory=records,previous_ending=previous[-1600:],outline=task.outlines.get(number,''))
    people={};clues={};facts=[]
    for record in records:
        for person in record['memory']['characters']:people[person['character_id']]=person
        for clue in record['memory']['foreshadowing']:clues[clue['clue_id']]=clue
        for fact in record['memory']['world_facts']:
            if fact not in facts:facts.append(fact)
    data['character_states']=list(people.values());data['foreshadowing']=list(clues.values());data['world_facts']=facts
    data['memory']=records[-1:]
    data['coverage']={'included_chapters':[r['number'] for r in data['memory']], 'omitted_chapters':[], 'scope':'必要最新状态和前章记忆优先，较早完整记忆按预算补充；未提供部分不能声称完整检查。'}
    for record in reversed(records[:-1]):
        data['memory'].insert(0,record)
        if request_cost('working_body',encode(data))>int(input_budget()*.65):
            data['memory'].pop(0)
        else:data['coverage']['included_chapters'].append(record['number'])
    data['coverage']['omitted_chapters']=[r['number'] for r in records if r['number'] not in data['coverage']['included_chapters']]
    return data
