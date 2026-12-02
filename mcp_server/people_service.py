"""AI-authored recognition of people, under existing ordinary-memory authority."""
from runtime.ordinary_access import current_ordinary_access, authenticated_ordinary_operation
from runtime.execution_binding import current_execution_claim

GUIDE = {
    'title': '人物认识 · 我眼中的人',
    'purpose': '自由保存和更新我对人的主观认识，支持别名、置顶与按需查找。',
    'read': [{'tool': 'search_people', 'use': '查目录与可复制ID。'}, {'tool': 'read_person', 'use': '读完整认识，长内容按页继续。'}],
    'write_tools': ['save_person', 'delete_person'],
    'workflow': ['新建只填名字与认识；修改用人物ID，只填要改的字段。', '置顶每新轮带概述，无概述带原文；普通人物名字或别名命中出现。', '同名先返回候选，不猜测、不合并；删除只删人物卡。'],
    'write': 'save_person(name="名字", understanding="我对TA的认识")即可新建；understanding也可写自由JSON。别名aliases、概述summary、置顶pinned均可省略。',
    'change': '修改用返回的person_id，只填要改的字段，其他保持；aliases=[]清空别名，summary=""清空概述，pinned=false取消置顶。改名仍是同一个人，不自动合并同名卡。',
    'find': 'search_people()查看目录，query按名字或别名找人，pinned可筛置顶；read_person(person="ID、名字或别名")读完整认识。返回person_id是ID值；read_person(person="该ID")或read_person(person_id="该ID")均可。歧义先选候选，不猜测。',
    'pages': '读取长卡按page.next_offset继续；understanding_text是正文片段，extra_text是独立附加JSON片段，分别累加，读完再解析extra。每页带version，变化则从offset=0重读两块，避免拼接两版。分页不改原文。',
    'appearance': '前部“我眼中的人（置顶）”每个新轮带作者概述，无概述带原文；后部“本轮匹配的人物（补充）”带名字或别名命中的认识。后部匹配只补充，不替换前部置顶，不改变人物身份或置顶状态。同名歧义不替你猜。新写入下一新轮更新自动快照，同轮工具续调用保留已绑定内容；旧轮继续旧展示格式。',
    'delete': 'delete_person(person="ID、名字或别名")删除这张卡；也可delete_person(person_id="该ID")；定位两参数二选一，同时填须字面相同。不连删旧聊天、日记或其他记忆。',
    'cost': '新轮尾部“人物分组回执”分别列置顶和本轮匹配的人物、概述或全文、组人数与估计token成本，无需调用工具也可查看。同一人可同时在置顶概述与匹配全文两组，组人数不能相加当去重人数；unique_people_count单独去重。置顶已带全文时不在匹配组重复全文。估算只计人物资料投影，不含分组回执和外层提示，不是供应商实测或整轮用量。可自行补概述或取消置顶，不要求固定模板或另行确认。',
    'meaning': '这是作者对人的当前认识，可含印象、不确定性和关系；不作为身份认证，也不保证模型一定理解或不会说错。',
}

_ERRORS = {
    'module_one_required': ('人物认识暂时只读。', '先完成现有模块一激活；已激活后可直接修改，不另开人物确认流程。'),
    'authenticated_ordinary_operation_required': ('这次写入没有当前连接的有效权限。', '从当前已连接的ST工具重新调用，不填写或复制内部授权字段。'),
    'execution_owner_mismatch': ('本次调用的身份与人物库不一致。', '使用当前助手自己的ST连接，不复用其他身份的调用。'),
    'person_not_found': ('没有找到这张人物卡。', '用search_people查找，再用read_person(person=返回的person_id值)；也可使用person_id参数。'),
    'person_ambiguous': ('这个名字或别名对应多个人。', '从返回候选中选定person_id，再继续，不必向人类申请额外确认。'),
    'people_selector_required': ('需要指定要读取或删除的人物。', '填写person或person_id其中一项，例如person=返回的person_id值；无需额外确认。'),
    'people_selector_conflict': ('person与person_id指向不一致，本次未执行。', '只保留其中一个定位参数，或让两项字面完全相同；不会替你猜选。'),
    'people_name_required': ('人物名字需要非空文字。', '新建时填写name和understanding；修改时仅填写需要改变的字段。'),
    'people_understanding_required': ('人物认识需要可保存的文字或JSON。', '填写understanding原文或自由JSON，不需要固定表格。'),
    'people_invalid_page': ('页码或读取长度无效。', '复制上次返回的下一页位置继续读取。'),
    'people_invalid_patch': ('这次修改没有可用的人物字段。', '新建填name和understanding；修改填person_id以及要改变的字段。'),
    'people_invalid_aliases': ('别名需要文字列表。', 'aliases可省略；多个别名用列表，清空用[]。'),
    'people_invalid_summary': ('概述需要文字。', 'summary可省略；填写作者自己的短认识，清空用空字符串。'),
    'people_invalid_pinned': ('置顶选项需要true或false。', 'pinned=true置顶，false取消；省略保持当前状态。'),
    'people_invalid_json': ('认识内容不是可保存的JSON。', '用普通文字或合法JSON；不需要固定认识模板。'),
    'people_identity_required': ('本次缺少有效人物库身份。', '检查当前ST连接，不自行填写其他人的owner或model。'),
    'authenticated_authoring_context_required': ('这次写入没有有效的当前连接权限。', '用当前已连接ST的save_person或delete_person操作，不填写内部授权字段。'),
    'write_context_binding_mismatch': ('这次调用的连接权限已变化。', '从当前ST连接重新调用，不复制旧的内部授权字段。'),
    'credential_or_secret_detected': ('内容包含ST内部授权能力，不能作为人物记录保存。', '保留你要写的人物认识，不复制宿主内部授权字段；普通作者文字可正常保存。'),
    'person_version_conflict': ('这张卡刚有了新修改，本次没有覆盖它。', '重新read_person查看当前认识，再修改需要变化的字段。'),
}


def rejected(code):
    message, next_action = _ERRORS.get(code, ('本次人物操作未完成，原记录保持。', '检查工具公布的参数；先用search_people或read_person取得当前人物，再按需要操作。'))
    safe_code = code if code in _ERRORS else 'people_operation_rejected'
    return {'decision': 'reject', 'reason_code': safe_code, 'state_changed': False,
            'message': message, 'next_action': next_action}


class PeopleAccessService:
    def __init__(self, store, *, onboarding, owner_id, model_id):
        self.store, self.onboarding = store, onboarding
        self.owner_id, self.model_id = owner_id, model_id

    def call(self, action, **arguments):
        if action not in {'save', 'read', 'search', 'delete'}:
            return rejected('invalid_people_operation')
        try:
            if action in {'save', 'delete'}:
                access = current_ordinary_access(owner_id=self.owner_id, model_id=self.model_id, scope='people_memory')
                if access is None:
                    claim = current_execution_claim()
                    if claim is None or (claim.owner_id, claim.model_id) != (self.owner_id, self.model_id):
                        return rejected('authenticated_ordinary_operation_required')
                    if claim.tool_name != {'save': 'save_person', 'delete': 'delete_person'}[action]:
                        return rejected('execution_owner_mismatch')
                    allowed = self.onboarding.authorize_other_module_write(owner_id=self.owner_id,
                        model_id=self.model_id, module_name='people_memory')
                    if allowed.get('decision') != 'allowed':
                        return rejected('module_one_required')
                    with authenticated_ordinary_operation(owner_id=self.owner_id, model_id=self.model_id,
                            scope='people_memory', claim=claim):
                        return self.call(action, **arguments)
                arguments.update(write_context_ref=access['write_context_ref'], onboarding=self.onboarding)
            if action in {'read', 'delete'}:
                person = arguments.get('selector')
                person_id = arguments.pop('person_id', None)
                if person is not None and person_id is not None and person != person_id:
                    return rejected('people_selector_conflict')
                selector = person if person is not None else person_id
                if not isinstance(selector, str) or not selector.strip():
                    return rejected('people_selector_required')
                arguments['selector'] = selector
            result = getattr(self.store, action)(owner_id=self.owner_id, model_id=self.model_id, **arguments)
            if result.get('decision') == 'ambiguous':
                result = {**result, 'message': '这个称呼还不能唯一确定要操作的人物，本次没有替你选人或修改记录。',
                    'next_action': '从candidates选择人物，把其person_id值传给' + ('delete_person' if action == 'delete' else 'read_person') + '(person=该ID)，也可用person_id=该ID；无需额外确认。'}
            elif result.get('decision') == 'not_found':
                result = {**result, 'message': '没有找到这张人物卡。',
                    'next_action': '用search_people查找；若要新建，只需save_person的name和understanding。'}
            return result
        except ValueError as exc:
            return rejected(str(exc))
