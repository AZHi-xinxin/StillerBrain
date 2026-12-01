"""Authenticated ordinary-memory organization, with no extra author workflow."""
from runtime.memory_consolidation import MemoryConsolidationStore
from runtime.ordinary_access import current_ordinary_access

GUIDE = {
    'discover': 'memory_timelines可零参数按最近记录时间查看组概览；view="hints"逐页查看整理提示，可选kind="merge"看同脑合并、kind="relation"看跨脑关联，默认all。kind只筛提示，不删记忆或组。精简入口为stbrain_manage(action="memory_timelines", arguments={...})。分组detail_cursor打开完整详情，hints_cursor打开提示列表，next_cursor继续分页，后续仅填cursor。refs可精确查看已归档来源，hint_id分页取得完整候选成员；自动提示的refs预览不是全集，带版本ref可直接用于关联。',
    'merge': 'stbrain_manage(action="merge_memories", arguments={"source_refs":["引用1","引用2"],"summary":"你重新写的摘要"})。四普通脑各自支持整理；跨脑请用attach_memory_relation建立关联，不能混成一条记忆。',
    'dismiss': 'stbrain_manage(action="dismiss_memory_hint", arguments={"hint_id":"提示返回的标识"})只关闭这一组来源成员的提示；仅hint_id必填，可选reason为本次说明，不持久保存或改变签名。不暂停浮现、不删除或改写记忆，重复关闭幂等。',
    'authoring': '摘要由AI重写，没有人称、模板、审核表、隔轮或来源独立次数要求。可选title、content、fields修改其他作者字段；content省略时按来源时间串联原文。',
    'automatic': '关键词去重合并，计划绑定和其他关系转到新记忆；来源归档不自动浮现，精确原文可查；已整理记录再合并时展开原始时间线。',
    'ordinary': '结果就是普通记忆；使用revise_memory自由修改，浮现规则与同脑普通记忆一致。写入正文上限100万字、摘要6.4万字，关键词不限制数量和长度；浮现预算保持原设置。',
    'timeline': '按记录日期排列，time_basis说明是情感来源时间source_timestamp、计划开始时间start_at、知识截至时间valid_as_of，还是存入时间created_at_fallback；不把它们混称为事情发生时间。分组为候选，AI决定哪些相关或重复，同脑同关键词三条及以上提醒整理，不强制合并。',
    'backfill_dates': '最近存入列表始终按created_at倒序，补录的旧事会出现在最近存入；只改正文日期不影响排序。情感source_timestamp可由AI在remember_emotional_memory填写，或用revise_memory的changes.source_timestamp修改；省略时原机制默认记录当时。补录需显式填原事发生时间，修改该字段不会改created_at。其他脑按time_basis解释日期，未知时保留未知，不编造具体时刻。',
}

class MemoryConsolidationAccessService:
    def __init__(self, stores, *, owner_id, model_id, onboarding=None, protected_values=()):
        self.store = MemoryConsolidationStore(stores)
        self.owner_id, self.model_id = owner_id, model_id
        self.onboarding = onboarding
        self.protected_values = tuple(x for x in protected_values if x)

    def call(self, action, **arguments):
        from runtime.credential_guard import contains_credential_or_secret
        from runtime.memory_consolidation import encode
        if contains_credential_or_secret(arguments) or any(x in encode(arguments) for x in self.protected_values):
            return {'decision':'reject','reason_code':'credential_or_secret_detected','state_changed':False}
        try:
            if action in {'merge', 'dismiss'}:
                access = current_ordinary_access(owner_id=self.owner_id,model_id=self.model_id,scope='memory_consolidation')
                if access is None:
                    from runtime.execution_binding import current_execution_claim
                    from runtime.ordinary_access import authenticated_ordinary_operation
                    from runtime.memory_consolidation import identity
                    claim = current_execution_claim()
                    if claim is None or (claim.owner_id,claim.model_id) != (self.owner_id,self.model_id):
                        return {'decision':'reject','reason_code':'authenticated_ordinary_operation_required','state_changed':False}
                    if self.onboarding is None:
                        return {'decision':'reject','reason_code':'module_one_required','state_changed':False}
                    # Dismissal authors only the consolidation hint receipt, not
                    # any brain's memory. Use its real scope for the existing
                    # module-one gate rather than borrowing a brain permission.
                    modules = ['memory_consolidation']
                    if action == 'merge':
                        names={'emotion':'emotional_memory_module_two','learning':'learning_memory_module_three','plan':'planning_memory_module_five','tool-card':'tool_guidance_module'}
                        refs = arguments.get('source_refs')
                        if not isinstance(refs, list):
                            raise ValueError('choose_two_or_more_memories')
                        modules = sorted({names[identity(ref)[0]] for ref in refs}) or modules
                    for module in modules:
                        allowed=self.onboarding.authorize_other_module_write(owner_id=self.owner_id,model_id=self.model_id,module_name=module)
                        if allowed.get('decision') != 'allowed':
                            return {'decision':'reject','reason_code':'module_one_required','state_changed':False}
                    with authenticated_ordinary_operation(owner_id=self.owner_id,model_id=self.model_id,scope='memory_consolidation',claim=claim):
                        return self.call(action,**arguments)
                arguments['access'] = access
            result = getattr(self.store, action)(owner_id=self.owner_id,model_id=self.model_id,**arguments)
        except ValueError as exc:
            # Runtime diagnostics are fixed codes, never arbitrary author text.
            import re
            code = str(exc)
            if not re.fullmatch(r'[a-z][a-z0-9_]{0,127}', code):
                code = 'invalid_memory_consolidation_arguments'
            rejected = {'decision':'reject','reason_code':code,'state_changed':False}
            if code == 'choose_memories_from_one_brain_keep_other_brains_linked':
                rejected.update(recommended_tool='attach_memory_relation',
                    next_action='跨脑来源保留为各自记忆；使用attach_memory_relation建立关联。同脑来源才可merge_memories。')
            cursor_actions = {
                'invalid_memory_timeline_cursor': '游标无效；重新按原hint_id、refs或query读取，复制返回的next_cursor或detail_cursor，续页只传cursor。',
                'memory_timeline_cursor_scope_mismatch': '游标不属于当前身份；在当前身份重新按hint_id、refs或query读取，不复用其他身份的游标。',
                'memory_timeline_cursor_with_filters': '续页只传cursor，不同时传hint_id、refs、query、include_content或其他筛选参数。',
                'memory_timeline_cursor_expired': '所选数据或分页版本已更新；重新按原hint_id、refs或query读取，概览可直接零参数重开，提示列表用view="hints"，再复制新游标续页。',
                'memory_timeline_selection_too_large': '本次读取选择过大；用一个hint_id或更小的refs集合重新读取，再按返回的游标续页。记忆没有被修改。',
                'invalid_memory_timeline_view': 'view省略或填groups查看组概览，填hints查看提示列表；查完整成员可直接传hint_id或refs，不必先读说明。',
                'invalid_memory_hint_kind': 'kind省略或填all看全部提示，merge看同脑合并，relation看跨脑关联；只筛展示提示，不改记忆浮现。',
            }
            if code in cursor_actions:
                rejected['next_action'] = cursor_actions[code]
            return rejected
        return result
