import io
import json
import zipfile
from fastapi.testclient import TestClient
from backend.app import create_app
from backend.projects import office_text
from tests.harness import ScriptedAgent

def setup(client):
    assert client.post('/api/auth/setup',json={'username':'tester','password':'a-secure-test-password'}).status_code==200
    return client.post('/api/tenants',json={'name':'Workspace A'}).json()['id']

def model(client,t):
    return client.post(f'/api/t/{t}/models',json={'name':'Test endpoint','provider':'custom_openai','model_name':'test-model','base_url':'http://127.0.0.1:9999/v1','api_key':'secret-test-value'}).json()['id']

def agent(client,t):
    return client.post(f'/api/t/{t}/models',json={'name':'Claude','provider':'claude_cli','model_name':'sonnet'}).json()['id']

def test_auth_required_and_first_setup_only(tmp_path):
    with TestClient(create_app(str(tmp_path),ScriptedAgent())) as c:
        assert c.get('/api/tenants').status_code==401
        setup(c)
        assert c.post('/api/auth/setup',json={'username':'other','password':'other-strong-password'}).status_code==409
        c.post('/api/logout')
        assert c.get('/api/tenants').status_code==401

def test_three_wrong_passwords_lock_login_across_restarts(tmp_path):
    state = tmp_path/'state'
    with TestClient(create_app(str(state), ScriptedAgent())) as c:
        setup(c)
        c.post('/api/logout')
        login = '/api/auth/login'
        wrong = {'username':'tester','password':'incorrect-long-password'}
        correct = {'username':'tester','password':'a-secure-test-password'}
        assert [c.post(login,json=wrong).status_code for _ in range(3)] == [401,401,429]
        locked = c.post(login,json=correct)
        assert locked.status_code == 429 and int(locked.headers['retry-after']) > 0
    with TestClient(create_app(str(state), ScriptedAgent())) as c:
        assert c.post(login,json=correct).status_code == 429
        with c.app.state.store.db() as db:
            db.execute('UPDATE login_failures SET locked_until=0, first_failure=0')
        assert c.post(login,json=correct).status_code == 200
        with c.app.state.store.db() as db:
            assert db.execute('SELECT COUNT(*) FROM login_failures').fetchone()[0] == 0

def test_https_login_uses_secure_cookie_and_hsts(tmp_path):
    with TestClient(create_app(str(tmp_path), ScriptedAgent()), base_url='https://frontier.example') as c:
        response = c.post('/api/auth/setup', json={'username':'tester','password':'a-secure-test-password'})
        assert response.status_code == 200
        assert 'Secure' in response.headers['set-cookie']
        assert response.headers['strict-transport-security'] == 'max-age=31536000'

def test_credentials_are_encrypted_and_never_returned(tmp_path):
    app=create_app(str(tmp_path),ScriptedAgent())
    with TestClient(app) as c:
        t=setup(c);m=model(c,t)
        assert 'secret-test-value' not in c.get(f'/api/t/{t}/models').text
        assert 'encrypted_key' not in c.get(f'/api/t/{t}/models').text
        assert 'secret-test-value' not in (tmp_path/'harness.db').read_bytes().decode('utf-8',errors='ignore')
        assert c.get(f'/api/t/{t}/models').json()[0]['key_hint']=='••••alue'

def test_foreign_ids_blocked_across_endpoints(tmp_path):
    with TestClient(create_app(str(tmp_path/'state'),ScriptedAgent())) as c:
        a=setup(c);b=c.post('/api/tenants',json={'name':'Workspace B'}).json()['id']
        m=model(c,a);first=agent(c,a);root=tmp_path/'work';root.mkdir()
        p=c.post(f'/api/t/{a}/projects',json={'name':'P','root':str(root)}).json()
        s=c.post(f'/api/t/{a}/projects/{p["id"]}/sessions',json={}).json()
        assert c.get(f'/api/t/{b}/projects').json()==[]
        assert c.get(f'/api/t/{b}/projects/{p["id"]}/files').status_code==403
        assert c.get(f'/api/t/{b}/projects/{p["id"]}/sessions/{s["id"]}').status_code==403
        assert c.post(f'/api/t/{b}/projects/{p["id"]}/sessions/{s["id"]}/instructions',json={'content':'hi','model_id':first,'mode':'read'}).status_code==403
        assert c.delete(f'/api/t/{b}/models/{m}').status_code==403
        assert c.post(f'/api/t/{b}/models/{first}/signin').status_code==403

def test_a_missing_project_folder_is_explained_not_a_bare_500(tmp_path):
    with TestClient(create_app(str(tmp_path/'state'),ScriptedAgent())) as c:
        t=setup(c);a=agent(c,t);root=tmp_path/'work';root.mkdir()
        p=c.post(f'/api/t/{t}/projects',json={'name':'P','root':str(root)}).json()
        s=c.post(f'/api/t/{t}/projects/{p["id"]}/sessions',json={}).json()
        root.rmdir()
        r=c.post(f'/api/t/{t}/projects/{p["id"]}/sessions/{s["id"]}/instructions',json={'content':'hi','model_id':a,'mode':'read'})
        assert r.status_code==409 and 'Reconnect the drive' in r.json()['detail']

def test_a_conversation_streams_its_turn_and_stays_inside_its_workspace(tmp_path):
    with TestClient(create_app(str(tmp_path/'state'),ScriptedAgent())) as c:
        t=setup(c);a=agent(c,t);root=tmp_path/'work';root.mkdir()
        p=c.post(f'/api/t/{t}/projects',json={'name':'P','root':str(root)}).json()
        s=c.post(f'/api/t/{t}/projects/{p["id"]}/sessions',json={}).json()
        route=f'/api/t/{t}/projects/{p["id"]}/sessions/{s["id"]}'
        assert c.post(route+'/instructions',json={'content':'Do the thing.','model_id':a,'mode':'edit'}).status_code==200
        with c.stream('GET',route+'/events') as stream:
            text=''.join(stream.iter_text())
        assert 'turn.started' in text and 'event: done' in text
        session=c.get(route).json()
        assert session['messages'][-1]['status']=='complete'
        b=c.post('/api/tenants',json={'name':'B'}).json()['id']
        assert c.get(route.replace(f'/t/{t}/',f'/t/{b}/')+'/events').status_code==403
        # A session can be renamed, pinned and archived in place; another workspace cannot touch it.
        renamed=c.patch(route,json={'name':'Auth work','pinned':True}).json()
        assert renamed['name']=='Auth work' and renamed['pinned'] is True and renamed['messages'][-1]['status']=='complete'
        assert c.patch(route,json={'archived':True}).json()['archived'] is True
        assert c.patch(route,json={'name':''}).status_code==422
        assert c.patch(route.replace(f'/t/{t}/',f'/t/{b}/'),json={'name':'X'}).status_code==403

def test_cross_origin_blocked(tmp_path):
    with TestClient(create_app(str(tmp_path),ScriptedAgent())) as c:
        assert c.post('/api/auth/setup',json={'username':'tester','password':'secure-password-for-test'},headers={'Origin':'https://attacker.example'}).status_code==403

def test_attachment_validation_and_references(tmp_path):
    with TestClient(create_app(str(tmp_path),ScriptedAgent())) as c:
        t=setup(c);m=model(c,t)
        a=c.post(f'/api/t/{t}/attachments',files={'file':('context.md',b'# Private context','text/markdown')}).json()
        assert a['name']=='context.md' and 'content' not in a
        bad=c.post(f'/api/t/{t}/attachments',files={'file':('binary.bin',b'\x00\xff','application/octet-stream')})
        assert bad.status_code==422
        from tests.test_projects import make_pdf
        scan=c.post(f'/api/t/{t}/attachments',files={'file':('scan.pdf',make_pdf(''),'application/pdf')})
        assert scan.status_code==422 and 'OCR' in scan.json()['detail']  # says what is missing, not that the file is broken
        old=c.post(f'/api/t/{t}/attachments',files={'file':('minutes.doc',b'\xd0\xcf\x11\xe0binary','application/msword')})
        assert old.status_code==422 and '.docx' in old.json()['detail']
        broken=c.post(f'/api/t/{t}/attachments',files={'file':('minutes.docx',b'PK\x03\x04binary','application/octet-stream')})
        assert broken.status_code==422
        for name,body,expected in office_samples():
            made=c.post(f'/api/t/{t}/attachments',files={'file':(name,body,'application/octet-stream')})
            assert made.status_code==200, made.text
            assert office_text(body,name[name.rindex('.'):])==expected

def office_samples():
    """Minimal .docx, .pptx and .xlsx files: just the XML parts the reader uses."""
    def office(parts):
        buffer=io.BytesIO()
        with zipfile.ZipFile(buffer,'w') as z:
            for part,body in parts.items():
                z.writestr(part,body)
        return buffer.getvalue()
    W='xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    A='xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
    S='xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    return [
        ('minutes.docx',office({'word/document.xml':f'<w:document {W}><w:body><w:p><w:r><w:t>Agenda </w:t></w:r><w:r><w:t>item one</w:t></w:r></w:p></w:body></w:document>'}),'Agenda item one'),
        ('deck.pptx',office({'ppt/slides/slide10.xml':f'<p:sld xmlns:p="x" {A}><a:p><a:r><a:t>Tenth</a:t></a:r></a:p></p:sld>','ppt/slides/slide2.xml':f'<p:sld xmlns:p="x" {A}><a:p><a:r><a:t>Second</a:t></a:r></a:p></p:sld>'}),'## Slide 1\nSecond\n\n## Slide 2\nTenth'),
        ('budget.xlsx',office({'xl/workbook.xml':f'<workbook {S}><sheets><sheet name="Q1" sheetId="1" r:id="rId1"/></sheets></workbook>',
            'xl/_rels/workbook.xml.rels':'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>',
            'xl/sharedStrings.xml':f'<sst {S}><si><t>Rent</t></si></sst>',
            'xl/worksheets/sheet1.xml':f'<worksheet {S}><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1"><v>1200</v></c></row></sheetData></worksheet>'}),'## Q1\nRent\t1200'),
    ]

def test_unowned_tenant_rejected_even_with_valid_session(tmp_path):
    app=create_app(str(tmp_path),ScriptedAgent())
    with TestClient(app) as c:
        t=setup(c)
        with app.state.store.db() as db:
            db.execute('UPDATE tenants SET owner=? WHERE id=?',('another-owner',t))
        assert c.get('/api/tenants').json()==[]
        assert c.get(f'/api/t/{t}/models').status_code==403
        assert c.put(f'/api/tenants/{t}',json={'name':'Take over'}).status_code==403

def test_session_slides_on_use_so_an_open_app_never_expires(tmp_path):
    import sqlite3,time
    from backend.app import SESSION_LIFETIME
    with TestClient(create_app(str(tmp_path),ScriptedAgent())) as c:
        setup(c)
        db=sqlite3.connect(tmp_path/'harness.db')
        db.execute('UPDATE sessions SET expires=?',(time.time()+60,));db.commit()
        assert c.get('/api/tenants').status_code==200
        remaining=db.execute('SELECT expires FROM sessions').fetchone()[0]-time.time()
        db.close()
        assert remaining>SESSION_LIFETIME/2

def test_desktop_managed_login_names_the_recovery(tmp_path):
    import sqlite3
    with TestClient(create_app(str(tmp_path),ScriptedAgent())) as c:
        setup(c)
        db=sqlite3.connect(tmp_path/'harness.db')
        db.execute("INSERT INTO users VALUES('desktop-owner','Local user','desktop-managed')");db.commit();db.close()
        r=c.post('/api/auth/login',json={'username':'Local user','password':'any-password-at-all'})
        assert r.status_code==401 and 'signs in automatically' in r.json()['detail']

def test_a_named_subscription_gets_its_own_directory_and_sign_in_command(tmp_path):
    with TestClient(create_app(str(tmp_path),ScriptedAgent())) as c:
        t=setup(c)
        second=c.post(f'/api/t/{t}/models',json={'name':'Claude seat two','provider':'claude_cli','model_name':'opus','account':'seat-2'}).json()
        default=c.post(f'/api/t/{t}/models',json={'name':'Claude default','provider':'claude_cli','model_name':'opus'}).json()
        command=c.post(f'/api/t/{t}/models/{second["id"]}/signin').json()
        # The directory is the credential boundary: it is inside this workspace, and the command
        # points the tool at it rather than at the sign-in already on the machine.
        assert command['variable']=='CLAUDE_CONFIG_DIR' and command['directory'].endswith('seat-2')
        assert t in command['directory'] and (tmp_path/'subscriptions'/t/'claude_cli'/'seat-2').is_dir()
        assert command['directory'] in command['command']
        # Without a named account there is no separate credential to sign in to.
        assert c.post(f'/api/t/{t}/models/{default["id"]}/signin').status_code==422
        assert c.get(f'/api/t/{t}/models').json()[0]['account'] in ('seat-2',None)

def test_dictation_refuses_a_model_that_cannot_transcribe(tmp_path):
    with TestClient(create_app(str(tmp_path),ScriptedAgent())) as c:
        t=setup(c)
        m=c.post(f'/api/t/{t}/models',json={'name':'Claude','provider':'claude_cli','model_name':'opus'}).json()['id']
        response=c.post(f'/api/t/{t}/transcribe',data={'model_id':m},files={'file':('speech.webm',b'not audio','audio/webm')})
        assert response.status_code==422 and 'compatible' in response.json()['detail']


def test_the_live_stream_reads_the_store_off_the_event_loop(tmp_path):
    # On the loop, a wait for the store's lock behind slow requests stops the server accepting anything at all.
    import threading
    with TestClient(create_app(str(tmp_path/'state'),ScriptedAgent())) as c:
        t=setup(c);a=agent(c,t);root=tmp_path/'work';root.mkdir()
        p=c.post(f'/api/t/{t}/projects',json={'name':'P','root':str(root)}).json()
        s=c.post(f'/api/t/{t}/projects/{p["id"]}/sessions',json={}).json()
        route=f'/api/t/{t}/projects/{p["id"]}/sessions/{s["id"]}'
        c.post(route+'/instructions',json={'content':'Do the thing.','model_id':a,'mode':'read'})
        store=c.app.state.store;events=store.events;threads=set()
        def watched(*args):
            threads.add(threading.current_thread().name)
            return events(*args)
        store.events=watched
        with c.stream('GET',route+'/events') as stream:
            assert 'event: done' in ''.join(stream.iter_text())
        assert threads and all(name.startswith('asyncio_') for name in threads)


def test_a_long_conversation_is_read_by_its_tail_and_listed_without_its_messages(tmp_path):
    with TestClient(create_app(str(tmp_path/'state'),ScriptedAgent())) as c:
        t=setup(c);root=tmp_path/'work';root.mkdir()
        p=c.post(f'/api/t/{t}/projects',json={'name':'P','root':str(root)}).json()
        s=c.post(f'/api/t/{t}/projects/{p["id"]}/sessions',json={}).json()
        store=c.app.state.store;session=store.get(t,'sessions',s['id'])
        session['messages']=[{'id':f'm{i}','role':'user' if i%2==0 else 'assistant','content':f'message {i}','status':'complete','changes':[{'id':f'c{i}','path':'a.txt','status':'added','before':None,'after':'x'*50}]} for i in range(7)]
        session['ledger']=[{'message_id':'m1'}]
        store.put(t,'sessions',session)
        route=f'/api/t/{t}/projects/{p["id"]}/sessions'
        tail=c.get(f'{route}/{s["id"]}',params={'tail':3}).json()
        assert [m['id'] for m in tail['messages']]==['m4','m5','m6'] and tail['message_count']==7 and tail['ledger']
        assert len(c.get(f'{route}/{s["id"]}',params={'tail':50}).json()['messages'])==7
        # A tail names each changed file and leaves its text for the one request that shows it.
        assert tail['messages'][-1]['changes']==[{'id':'c6','path':'a.txt','status':'added','before':None,'after':None,'text_omitted':1}]
        assert c.get(f'{route}/{s["id"]}/changes/c6').json()['after']=='x'*50 and c.get(f'{route}/{s["id"]}/changes/nope').status_code in (403,404)
        whole=c.get(f'{route}/{s["id"]}').json()  # Asked for whole, answered whole.
        assert len(whole['messages'])==7 and whole['messages'][-1]['changes'][0]['after']=='x'*50
        listed=c.get(route).json()
        assert len(listed)==1 and listed[0]['message_count']==7 and 'ledger' not in listed[0]
        assert [m['id'] for m in listed[0]['messages']]==['m6'] and 'changes' not in listed[0]['messages'][0]
        # Another project's address never reads this conversation, tail or not.
        elsewhere=tmp_path/'elsewhere';elsewhere.mkdir()
        other=c.post(f'/api/t/{t}/projects',json={'name':'Q','root':str(elsewhere)}).json()
        assert c.get(f'/api/t/{t}/projects/{other["id"]}/sessions/{s["id"]}',params={'tail':3}).status_code in (403,404)
