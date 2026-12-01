"""Synthetic people CRUD through real MCP wrappers, including compact and leases."""
from __future__ import annotations
import asyncio
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOLS = ('save_person', 'read_person', 'search_people', 'delete_person')


class PeopleToolContractTests(unittest.TestCase):
    def test_scope_and_profile_are_exact(self):
        from runtime.ordinary_access import tool_scope, ordinary_write_scope
        from runtime.execution_profiles import ACTIVE_PROFILE, ARCHIVING_PROFILE, profile_allows_tool
        from runtime.compact_tool_routes import resolve_compact_action, CATEGORIES
        self.assertEqual(TOOLS, CATEGORIES['people'][1])
        for name in TOOLS:
            self.assertEqual('people_memory', tool_scope(name, {}))
            self.assertEqual(None if name in {'read_person', 'search_people'} else 'people_memory', ordinary_write_scope(name, {}))
            for profile in (ACTIVE_PROFILE, ARCHIVING_PROFILE):
                self.assertEqual(name in {'read_person', 'search_people'}, profile_allows_tool(profile, name, {}))
            self.assertEqual((name, {}), resolve_compact_action({'action': name}))

    def test_help_is_static_and_does_not_require_confirmation(self):
        from mcp_server.usage_guide import module_usage_guide
        for simple in (False, True):
            guide = module_usage_guide('people_memory', simple=simple)
            self.assertFalse(guide['state_changed'])
            self.assertFalse(guide['write_context_created'])
            self.assertIn('无需额外确认', guide['authorization'])
            self.assertIn('估计', guide['cost'])
            self.assertIn('read_person(person="该ID")',guide['find'])
            self.assertIn('delete_person(person_id="该ID")',guide['delete'])
            self.assertIn('understanding_text',guide['pages'])
            self.assertIn('extra_text',guide['pages'])
            self.assertIn('无概述带原文', guide['workflow'][1])
            guide['workflow'].append('test mutation')
            self.assertNotIn('test mutation', module_usage_guide('people_memory', simple=simple)['workflow'])

    def test_errors_do_not_reflect_caller_values(self):
        from mcp_server.people_service import rejected
        marker = 'synthetic-private-error-value'
        self.assertNotIn(marker, json.dumps(rejected(marker)))
        for code in ('people_name_required', 'people_invalid_aliases', 'people_invalid_page'):
            result = rejected(code)
            self.assertEqual(code, result['reason_code'])
            self.assertTrue(result['message'] and result['next_action'])
            self.assertFalse(result['state_changed'])

    def test_simple_native_and_compact(self):
        self.run_probe('simple-memory-v1')

    def test_legacy_bound_native_and_compact(self):
        self.run_probe('')

    def run_probe(self, profile):
        env = {k: v for k, v in os.environ.items() if k.upper() in
            {'PATH', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'TEMP', 'TMP', 'SYSTEMDRIVE'}}
        with tempfile.TemporaryDirectory(prefix='people-mcp-synthetic-') as tmp:
            d = Path(tmp)
            env.update(STBRAIN_ACCESS_PROFILE=profile, STBRAIN_MCP_TOKEN='synthetic-people-token-' + 'a'*40,
                STBRAIN_WAKE_SECRET='synthetic-people-wake-' + 'b'*40,
                STBRAIN_OWNER_ID='synthetic-people-owner', STBRAIN_MODEL_ID='synthetic-people-model',
                STBRAIN_DB_PATH=str(d/'main.db'), STBRAIN_LEARNING_IDEA_DB_PATH=str(d/'idea.db'),
                STBRAIN_HALLUCINATION_VAULT_DB_PATH=str(d/'vault.db'), STBRAIN_REQUIRE_EXECUTION_BINDING='1',
                STBRAIN_EXECUTION_EPOCH='synthetic-people-epoch', PYTHONDONTWRITEBYTECODE='1',
                PYTHONNOUSERSITE='1', PYTHONIOENCODING='utf-8', HOME=str(d))
            result = subprocess.run([sys.executable, '-B', '-m', 'mcp_server.tests.test_people_tools', '--probe'],
                cwd=Path(__file__).resolve().parents[2], env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(0, result.returncode, result.stderr)
        proof = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual('PASS', proof['status'])
        print(json.dumps(proof, ensure_ascii=False))


async def probe():
    from mcp_server import server
    from tests.test_onboarding import ModuleOneOnboardingTests
    from runtime.execution_binding import canonical_hash, current_execution_claim
    from runtime.people_memory import PeopleMemoryStore
    checks = []
    def check(ok, label):
        if not ok: raise AssertionError(label)
        checks.append(label)
    async def call(name, arguments):
        # Match a transport's fresh decoded JSON object. Existing compact dispatch
        # attaches its host execution reference to that request-local inner map.
        payload = json.loads(json.dumps(arguments, ensure_ascii=False))
        blocks, result = await server.mcp.call_tool(name, payload)
        check(json.loads(blocks[0].text) == result, 'text-structured:' + name)
        return result
    scope = dict(owner_id=server.OWNER_ID, model_id=server.MODEL_ID)
    database = Path(os.environ['STBRAIN_DB_PATH'])
    def wakes():
        with sqlite3.connect(database) as c:
            return c.execute('SELECT count(*) FROM brain_wake_sessions').fetchone()[0]
    empty = await call('search_people', {})
    check(empty['decision'] == 'listed' and empty['items'] == [], 'read-before-activation')
    blocked = await call('save_person', {'name': 'Before', 'understanding': 'not authorized yet'})
    check(blocked['decision'] == 'reject', 'write-before-activation-rejected')
    fixture = ModuleOneOnboardingTests(); fixture.database=database;fixture.store=server.onboarding
    fixture.owner=server.OWNER_ID;fixture.model=server.MODEL_ID;fixture.bootstrap_live()
    entries = [{'canonical_name': name, 'schema_hash': canonical_hash(server.mcp._tool_manager.get_tool(name).parameters)}
        for name in (*TOOLS, 'stbrain_manage')]
    catalog = {'contract': 'advertised-tools/1', 'catalog_complete': True,
        'catalog_hash': canonical_hash(entries), 'entries': entries}
    wake = server.onboarding.issue_wake(**scope, host_id='host:synthetic', thread_id='thread:synthetic',
        source_kind='human_message', source_event_id='people-transport')
    prepared = server.onboarding.build_pre_generation_context(**scope, wake_id=wake['wake_id'],
        wake_capability=wake['wake_capability'], source_digest='people-transport',
        host_contract_digest='synthetic-contract', advertised_tools=catalog)
    check(prepared['decision'] == 'context_prepared', 'synthetic-context-prepared')
    server.onboarding.confirm_context_injected(**scope, wake_id=wake['wake_id'], wake_capability=wake['wake_capability'],
        context_hash=prepared['context_hash'])
    sequence = 0
    def issue(name, args, advertised=None):
        nonlocal sequence
        sequence += 1; advertised = advertised or name
        issued = server._execution_store.issue_batch(**scope, wake_id=wake['wake_id'], wake_capability=wake['wake_capability'],
            batch_id='people-batch-'+str(sequence), revision=1, calls=[{'call_id': 'people-call-'+str(sequence),
                'canonical_tool': name, 'advertised_name': advertised,
                'schema_hash': next(x['schema_hash'] for x in entries if x['canonical_name']==advertised),
                'catalog_hash': catalog['catalog_hash'], 'arguments_hash': canonical_hash(args)}])
        return issued['executions'][0]['execution_ref']
    async def write(name, args, compact=False, force_signed=False):
        if compact:
            payload={'action': name, 'arguments': args}
            if force_signed or not server.SIMPLE_MEMORY_ACCESS: payload['execution_ref']=issue(name,args,'stbrain_manage')
            return await call('stbrain_manage', payload)
        payload=dict(args)
        if force_signed or not server.SIMPLE_MEMORY_ACCESS: payload['execution_ref']=issue(name,args)
        return await call(name,payload)
    initial_wakes=wakes()
    original=' 我对TA的认识：这是主观理解。\r\n密码是合成例子，不是授权字段。 '
    saved=await write('save_person', {'name':'小河','understanding':original}, compact=True)
    check(saved['decision']=='saved', 'minimal-create')
    item=saved['item']; pid=item['person_id']
    check(item['version']==1 and not item['pinned'], 'create-defaults')
    def people_rows():
        with sqlite3.connect(database) as db:
            return [db.execute('SELECT * FROM '+name+' ORDER BY 1,2,3,4').fetchall()
                    for name in ('people_memory_cards','people_memory_versions')]
    for compact in (False, True):
        for args in ({'person_id':pid},{'person':pid,'person_id':pid}):
            result=await call('stbrain_manage',{'action':'read_person','arguments':args}) if compact else await call('read_person',args)
            check(result['decision']=='read' and result['item']['understanding_text']==original,'read-selector-alias:'+str(compact))
        for args,code in (({},'people_selector_required'),({'person_id':' '},'people_selector_required'),
                          ({'person':pid,'person_id':'different-private-id'},'people_selector_conflict')):
            unchanged=people_rows()
            result=await call('stbrain_manage',{'action':'read_person','arguments':args}) if compact else await call('read_person',args)
            check(result['decision']=='reject' and result['reason_code']==code and result['state_changed'] is False,'read-selector-reject:'+str(compact))
            check('different-private-id' not in json.dumps(result),'selector-conflict-no-value-echo')
            result=await write('delete_person',args,compact=compact)
            check(result['decision']=='reject' and result['reason_code']==code and result['state_changed'] is False,'delete-selector-reject:'+str(compact))
            check(people_rows()==unchanged,'invalid-selector-no-people-write')
        for equal_both in (False,True):
            extra=await write('save_person',{'name':'alias-delete','understanding':'synthetic only'})
            extra_id=extra['item']['person_id'];args={'person_id':extra_id}
            if equal_both:args['person']=extra_id
            result=await write('delete_person',args,compact=compact)
            check(result['decision']=='deleted','delete-selector-alias:'+str(compact)+':'+str(equal_both))
    # Failed selections cannot mutate the original card or create versions for it.
    with sqlite3.connect(database) as db:
        check(db.execute('SELECT version,deleted FROM people_memory_cards WHERE person_id=?',(pid,)).fetchone()==(1,0),'selector-rejections-original-unchanged')
    for name in ('read_person','delete_person'):
        schema=server.mcp._tool_manager.get_tool(name).parameters
        check(schema['type']=='object' and not {'person','person_id'}.intersection(schema.get('required',[])), 'flat-optional-selector-schema')
        check({'person','person_id'}<=set(schema['properties']) and schema['additionalProperties'] is False,'selector-alias-strict-schema')
    read=await call('read_person', {'person':pid})
    check(read['item']['understanding_text']==original and read['page']['complete'], 'literal-body-roundtrip')
    updated=await write('save_person', {'person_id':pid,'name':'河','aliases':['小河','同桌'],'pinned':True})
    check(updated['decision']=='saved' and updated['item']['person_id']==pid, 'rename-stable-id')
    check(updated['item']['pinned_uses_full_text'], 'pinned-no-summary-full-text-cost')
    check((await call('read_person', {'person':'小河'}))['item']['understanding_text']==original, 'partial-update-keeps-body')
    summary=await write('save_person', {'person_id':pid,'summary':'我认识的老朋友。'}, compact=True)
    check(not summary['item']['pinned_uses_full_text'], 'authored-summary-cost')
    second=await write('save_person', {'name':'另一人','understanding':{'认识':'不同的人','关系':['同事','朋友']},'aliases':['同桌']})
    check(second['item']['person_id']!=pid, 'distinct-person')
    ambiguous=await call('read_person',{'person':'同桌'})
    check(ambiguous['decision']=='ambiguous' and len(ambiguous['candidates'])==2, 'alias-ambiguity-candidates')
    removed=await write('delete_person',{'person':'同桌'},compact=True)
    check(removed['decision']=='ambiguous', 'ambiguous-delete-no-write')
    listing=await call('search_people',{'pinned':True})
    check([x['person_id'] for x in listing['items']]==[pid], 'pinned-filter')
    clear=await write('save_person',{'person_id':pid,'aliases':[],'summary':'','pinned':False})
    check(not clear['item']['pinned'] and clear['item']['aliases']==[] and clear['item']['summary']=='', 'explicit-clear')
    same=await write('save_person',{'name':'河','understanding':'另一个同名认识'})
    check(same['item']['person_id']!=pid, 'same-name-create-does-not-merge')
    check((await call('read_person',{'person':'河'}))['decision']=='ambiguous', 'same-name-ambiguity')
    long_text='合成🙂𠀀正文\n'*1600
    long=await write('save_person',{'name':'长卡','understanding':long_text})
    joined=''; offset=0; pages=0
    while True:
        page=await call('read_person',{'person':long['item']['person_id'],'offset':offset,'limit':137})
        joined+=page['item']['understanding_text']; pages+=1
        if not page['page']['has_more']: break
        next_offset=page['page']['next_offset'];check(next_offset>offset,'forward-page');offset=next_offset
        check(pages<200,'bounded-pages')
    check(joined==long_text,'unicode-pages-complete')
    generic=await write('save_person', {'name':'单一候选','understanding':'仍需选明确ID','aliases':['朋友']})
    generic_read=await call('read_person', {'person':'朋友'})
    check(generic_read['decision']=='ambiguous' and len(generic_read['candidates'])==1, 'generic-reference-not-guessed')
    check('多个人' not in generic_read['message'], 'single-generic-candidate-accurate-wording')
    internal=await write('save_person', {'name':'internal-rejected','understanding':wake['wake_capability']})
    check(internal['decision']=='reject' and wake['wake_capability'] not in json.dumps(internal), 'internal-capability-not-stored-or-reflected')
    other=PeopleMemoryStore(database).search(owner_id='different-owner',model_id=server.MODEL_ID)
    check(other['items']==[],'owner-isolation')
    check(PeopleMemoryStore(database).search(owner_id=server.OWNER_ID,model_id='different-model')['items']==[], 'model-isolation')
    missing=await call('read_person',{'person':'not-a-real-person'})
    check(missing['decision']=='not_found' and missing['next_action'],'not-found-human-guidance')
    bad=await write('save_person',{'name':'missing-understanding'})
    check(bad['decision']=='reject' and bad.get('next_action'),'missing-content-guidance')
    signed_args={'person_id':pid,'summary':'本轮合法新概述'}; ref=issue('save_person',signed_args)
    drift=await call('save_person',{**signed_args,'summary':'drift','execution_ref':ref})
    check(drift['decision']=='reject','signed-drift-rejected')
    valid=await call('save_person',{**signed_args,'execution_ref':ref})
    check(valid['decision']=='saved' and current_execution_claim() is None,'signed-valid-claim-cleared')
    replay=await call('save_person',{**signed_args,'execution_ref':ref})
    check(replay['decision']=='reject','signed-replay-rejected')
    deleted=await write('delete_person',{'person':pid},compact=True)
    check(deleted['decision']=='deleted','delete-exact-id')
    check((await call('read_person',{'person':pid}))['decision']=='not_found','deleted-not-read')
    check((await call('read_person',{'person':same['item']['person_id']}))['decision']=='read','same-name-other-preserved')
    check(wakes()==initial_wakes,'crud-does-not-create-wake')
    schema=server.mcp._tool_manager.get_tool('save_person').parameters
    check(not set(schema.get('required',[]))-{'name','understanding'},'no-extra-required-fields')
    check(not {'write_context_ref','expected_version','confirmation','signature'}.intersection(schema['properties']), 'no-author-mechanical-fields')
    invalid=await call('read_person',{'person':'synthetic-private-selector','offset':'invalid-private-offset'})
    check(invalid['decision']=='reject' and invalid.get('next_action'), 'invalid-native-human-guidance')
    check('synthetic-private-selector' not in json.dumps(invalid) and 'invalid-private-offset' not in json.dumps(invalid), 'invalid-values-not-reflected')
    invalid_compact=await call('stbrain_manage',{'action':'read_person','arguments':{'person':'synthetic-private-selector','offset':'invalid-private-offset'}})
    check(invalid_compact['decision']=='reject' and invalid_compact.get('next_action'), 'invalid-compact-human-guidance')
    help_result=await call('stbrain_help',{'module':'people_memory'})
    check('无需额外确认' in help_result['authorization'] and help_result['state_changed'] is False,'real-static-help')
    category=await call('stbrain_tools',{'category':'people'})
    check(set(category['actions'])==set(TOOLS),'compact-category')
    return {'status':'PASS','profile':'simple' if server.SIMPLE_MEMORY_ACCESS else 'legacy','checks':len(checks),'pages':pages}


async def isolated_probe():
    def deny(*a,**k): raise AssertionError('network-forbidden')
    with ExitStack() as guard:
        for name in ('socket.socket.connect','socket.socket.connect_ex','socket.socket.sendto','socket.create_connection','socket.getaddrinfo'):
            guard.enter_context(patch(name,side_effect=deny))
        return await probe()

if __name__=='__main__':
    if sys.argv[1:]==['--probe']:
        print(json.dumps(asyncio.run(isolated_probe()),ensure_ascii=False))
    else: unittest.main()
