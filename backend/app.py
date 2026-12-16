"""Amnezia Control HTTP application. All records are local to this VPS."""
import base64
import io
import ipaddress
import json
import os
import re
import secrets
import shutil
import threading
import time
from collections import defaultdict
from functools import wraps
from pathlib import Path
from flask import Flask, abort, jsonify, request, send_from_directory, session
from werkzeug.exceptions import HTTPException
from core import (Problem, GENERATIONS, PARAMS, command, keys, key, number, host,
                  endpoint, parameters, parse_config, binary, config_path, atomic_text, service)
import state
import versions
from provision import create_profile, ensure_profile, cleanup_profile, CLIENT_VERSIONS
from password_hash import hash_password
import hashlib
import hmac

ROOT=Path(os.environ.get('AMNEZIA_CONTROL_ROOT',Path(__file__).resolve().parents[1]))
DIST=ROOT/'dist'
app=Flask(__name__,static_folder=None)
app.secret_key=os.environ.get('AMNEZIA_CONTROL_SECRET') or secrets.token_hex(32)
app.config.update(MAX_CONTENT_LENGTH=9*1024*1024,SESSION_COOKIE_HTTPONLY=True,SESSION_COOKIE_SAMESITE='Strict',PERMANENT_SESSION_LIFETIME=28800)
ATTEMPTS=defaultdict(list)

@app.before_request
def origin_check():
    if request.path.startswith('/api/') and request.method not in ('GET','HEAD','OPTIONS'):
        if not hmac.compare_digest(str(session.get('csrf','')),str(request.headers.get('X-CSRF-Token',''))) or not session.get('csrf'):
            return jsonify(error='Session expired. Reload the page.',code='csrf_invalid'),403

@app.after_request
def no_cache(response):
    response.headers['Cache-Control']='no-store'
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['X-Frame-Options']='DENY'
    response.headers['Referrer-Policy']='same-origin'
    return response

@app.errorhandler(Problem)
def problem(exc): return jsonify(error=str(exc)),exc.status

@app.errorhandler(HTTPException)
def http_error(exc): return jsonify(error=exc.description),exc.code

@app.errorhandler(Exception)
def unexpected(exc):
    app.logger.error('Request failed (%s)',type(exc).__name__)
    return jsonify(error='Internal error. Check service journal.'),500

def auth(fn):
    @wraps(fn)
    def wrapped(*args,**kwargs):
        with state.connection() as con:
            valid=session.get('user') and session.get('revision','0')==state.value(con,'auth_revision','0')
        if not valid: raise Problem('Please sign in',401)
        return fn(*args,**kwargs)
    return wrapped

def body(): return request.get_json(silent=True) or {}

def password_ok(password, encoded):
    try:
        raw=base64.b64decode(encoded,validate=True)
        return hmac.compare_digest(hashlib.scrypt(password.encode(),salt=raw[:16],n=16384,r=8,p=1),raw[16:])
    except (ValueError,TypeError): return False

def profile_by_id(con, ident):
    row=con.execute('SELECT * FROM profiles WHERE id=?',(ident,)).fetchone()
    if not row: raise Problem('VPN profile not found',404)
    return dict(row)

def client_by_id(con, ident):
    row=con.execute('SELECT * FROM clients WHERE id=?',(ident,)).fetchone()
    if not row: raise Problem('Client not found',404)
    return dict(row)

def public_client(row):
    result={k:v for k,v in dict(row).items() if k not in ('private_key','preshared_key','config')}
    result['downloadable']=bool(row['private_key'] or row['download_variant_id'])
    now=time.time()
    if not row['enabled']: status='disabled'
    elif row['blocked_reason']=='expired' or row['expires_at'] and int(row['expires_at'])<=now: status='expired'
    elif row['blocked_reason']=='quota' or row['quota_bytes'] and row['used_bytes']>=row['quota_bytes']: status='quota'
    elif row['handshake'] and 0<=now-row['handshake']<180: status='online'
    else: status='offline'
    result['status']=status
    result['online']=status=='online'
    return result

def expiry(value):
    if value in (None,'',0): return ''
    return str(number(value,1,4102444800))

@app.get('/api/me')
def me():
    session.setdefault('csrf',secrets.token_hex(32))
    with state.connection() as con:
        authenticated=bool(session.get('user') and session.get('revision','0')==state.value(con,'auth_revision','0'))
        return jsonify(authenticated=authenticated,user=session.get('user') if authenticated else None,csrf=session['csrf'],language=state.value(con,'language','ru'))

@app.post('/api/login')
def login():
    data=body(); ip=request.remote_addr; now=time.time(); ATTEMPTS[ip]=[t for t in ATTEMPTS[ip] if now-t<300]
    if len(ATTEMPTS[ip])>=10: raise Problem('Too many attempts. Wait 5 minutes.',429)
    with state.connection() as con:
        if data.get('username')!=state.value(con,'admin_user') or not password_ok(str(data.get('password','')),state.value(con,'admin_password')):
            ATTEMPTS[ip].append(now); raise Problem('Invalid login or password',401)
        session.clear(); session.update(user=data['username'],csrf=secrets.token_hex(32),revision=state.value(con,'auth_revision','0')); session.permanent=True
        ATTEMPTS.pop(ip,None)
    return jsonify(ok=True,csrf=session['csrf'])

@app.post('/api/logout')
def logout(): session.clear(); return jsonify(ok=True)

@app.get('/api/summary')
@auth
def summary():
    with state.connection() as con:
        clients=[public_client(r) | {'versions':versions.options(con,r)} for r in con.execute('SELECT * FROM clients ORDER BY id')]
        profiles=[]
        for row in con.execute('SELECT * FROM profiles ORDER BY id'):
            p=dict(row); _,error=state.ENGINE.stats(p)
            profiles.append({k:v for k,v in p.items() if k!='private_key'} | {'active':not bool(error)})
        events=[dict(r) for r in con.execute('SELECT * FROM events ORDER BY id DESC LIMIT 25')]
        panel={'domain':state.value(con,'panel_domain'),'ip':state.value(con,'panel_ip'),'port':int(state.value(con,'panel_port','8080')),'language':state.value(con,'language','ru'),'vpn_host':state.value(con,'vpn_host')}
        import as_profiles
        import client_dns
        panel.update(client_dns.config(con))
        panel['dns_status'] = client_dns.status(con)
        as_status = as_profiles.export_status(con)
    return jsonify(clients=clients,profiles=profiles,events=events,panel=panel,
                   capabilities={'wireguard':bool(shutil.which('wg')),'amneziawg':bool(shutil.which('awg')),'generations':GENERATIONS,'client_versions':CLIENT_VERSIONS},
                   as_status=as_status,version='0.7.8-beta.9')

@app.get('/api/warp')
@auth
def warp_status():
    import warp
    return jsonify(**warp.status())

@app.post('/api/warp/<action>')
@auth
def warp_action(action):
    import warp
    return jsonify(**warp.queue(action,body())),202

@app.get('/api/traffic')
@auth
def traffic_report():
    period=request.args.get('period','day')
    if period not in ('day','week','month'): raise Problem('Invalid period',400)
    ident=request.args.get('client_id')
    if ident is not None:
        if not re.fullmatch(r'[1-9][0-9]{0,9}',ident): raise Problem('Invalid client ID',400)
        ident=int(ident)
        with state.connection() as con: client_by_id(con,ident)
    import traffic
    try:
        result=traffic.report(period,client_id=ident)
        with state.connection() as con:
            names={r['id']:r['name'] for r in con.execute('SELECT id,name FROM clients')}
        result['clients']=[r | {'name':names[r['id']]} for r in result['clients'] if r['id'] in names]
        return jsonify(result)
    except Exception:
        return jsonify(error='Traffic statistics unavailable; VPN is unaffected'),503

@app.get('/api/clients')
@auth
def clients():
    with state.connection() as con: return jsonify(clients=[public_client(r) | {'versions':versions.options(con,r)} for r in con.execute('SELECT * FROM clients ORDER BY id')])

@app.post('/api/profiles')
@auth
def add_profile():
    with state.LOCK,state.connection() as con:
        profile=create_profile(con,body())
    return jsonify(ok=True,id=profile['id']),201

@app.get('/api/profiles/<int:ident>/endpoint-check')
@auth
def check_profile_endpoint(ident):
    from endpoints import check
    with state.connection() as con:
        profile = profile_by_id(con, ident)
    return jsonify(check(profile))

@app.patch('/api/profiles/<int:ident>')
@auth
def edit_profile(ident):
    data=body()
    with state.LOCK,state.connection() as con:
        p=profile_by_id(con,ident)
        if 'endpoint' in data: p['endpoint']=endpoint(data['endpoint'])
        if 'name' in data: p['name']=str(data['name']).strip()[:60]
        # Existing obfuscation changes invalidate client files: explicit opt-in required.
        if 'params' in data:
            if not data.get('confirm_regenerate'): raise Problem('Confirm reissue of all client files',409)
            p['params']=json.dumps(parameters(p['version'],data['params']))
        con.execute('UPDATE profiles SET name=?,endpoint=?,params=? WHERE id=?',(p['name'],p['endpoint'],p['params'],ident))
        if 'params' in data: state.sync(con,p)
        state.audit(con,'VPN profile updated: '+p['name'])
    return jsonify(ok=True)

@app.post('/api/clients')
@auth
def add_clients():
    data=body(); count=number(data.get('count',1),1,25)
    name=str(data.get('name','')).strip()
    if len(name)>30: raise Problem('Name limit: 30 characters')
    quota=number(data.get('quota_bytes',0),0,10**16); expires=expiry(data.get('expires_at'))
    with state.LOCK,state.connection() as con:
        if data.get('protocol'):
            p,created_profile=ensure_profile(con,data['protocol'],data.get('version','3.1'))
        else:
            p=profile_by_id(con,data.get('profile_id'));created_profile=False
        try:
            first=int(state.value(con,'next_client_number','1'))
            network=ipaddress.ip_interface(p['address']).network
            taken=state.taken_addresses(con)
            taken.add(str(ipaddress.ip_interface(p['address']).ip))
            free=[str(ip)+'/32' for ip in network.hosts() if str(ip) not in taken]
            if len(free)<count: raise Problem('Subnet is full')
            ids=[]
            for i in range(count):
                cname=(name if count==1 else (name[:26]+f' {i+1:02d}')) if name else f'User {first+i:02d}'
                private,public=keys(binary(p)); psk=key(command(binary(p),'genpsk'))
                cur=con.execute('INSERT INTO clients(name,description,protocol,version,address,public_key,private_key,preshared_key,endpoint,traffic_limit,expires_at,enabled,created_at,config,profile_id,quota_bytes) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (cname,str(data.get('description',''))[:500],p['protocol'],p['version'],free[i],public,private,psk,'','',expires,1,int(time.time()),'',p['id'],quota))
                ids.append(cur.lastrowid); state.audit(con,'Client created: '+cname)
            state.put(con,'next_client_number',first+count)
            state.sync(con,p)
        except Exception:
            if created_profile: cleanup_profile(p)
            raise
    return jsonify(ok=True,ids=ids,profile_id=p['id'],endpoint=p['endpoint'],protocol=p['protocol'],version=p['version'],udp_port=p['port']),201

@app.patch('/api/clients/<int:ident>')
@auth
def edit_client(ident):
    data=body()
    with state.LOCK,state.connection() as con:
        c=client_by_id(con,ident); p=profile_by_id(con,c['profile_id'])
        original=dict(c)
        if 'download_variant_id' in data:
            variant=data['download_variant_id']
            if type(variant) is not int or variant<0: raise Problem('Invalid client version')
            if variant and not con.execute('SELECT 1 FROM client_variants WHERE id=? AND client_id=?',(variant,ident)).fetchone():
                raise Problem('Client version not found',404)
            c['download_variant_id']=variant
        for name in ('name','description','endpoint'):
            if name in data: c[name]=str(data[name]).strip()
        if not c['name'] or len(c['name'])>30: raise Problem('Name: 1–30 characters')
        if len(c['description'])>500: raise Problem('Description too long')
        if c['endpoint']: c['endpoint']=endpoint(c['endpoint'])
        if 'enabled' in data:
            if type(data['enabled']) is not bool: raise Problem('enabled must be boolean')
            c['enabled']=int(data['enabled'])
        if 'quota_bytes' in data: c['quota_bytes']=number(data['quota_bytes'],0,10**16)
        if 'expires_at' in data: c['expires_at']=expiry(data['expires_at'])
        if data.get('reset_usage'): c['used_bytes']=0
        c['blocked_reason']='quota' if c['quota_bytes'] and c['used_bytes']>=c['quota_bytes'] else ('expired' if c['expires_at'] and int(c['expires_at'])<time.time() else '')
        names=['name','description','endpoint','enabled','quota_bytes','expires_at','used_bytes','blocked_reason','download_variant_id']
        con.execute('UPDATE clients SET '+','.join(k+'=?' for k in names)+' WHERE id=?',tuple(c[k] for k in names)+(ident,))
        profiles=state.client_profiles(con,ident) if any(c[k]!=original[k] for k in ('enabled','blocked_reason')) else []
        # Metadata applies to every generation. Restore all interfaces if one fails.
        previous=[]
        with state.connection() as source:
            previous=[(p,state.all_peers(source,p['id'])) for p in profiles]
        try:
            for p in profiles: state.sync(con,p)
            state.audit(con,'Client updated: '+c['name']);con.commit()
        except Exception:
            con.rollback();failed=False
            for p,peers in previous:
                try: state.ENGINE.apply(p,peers)
                except Exception: failed=True
            if failed: raise Problem('Client update failed; VPN rollback needs attention',503)
            raise
    return jsonify(ok=True)

@app.delete('/api/clients/<int:ident>')
@auth
def delete_client(ident):
    from client_actions import delete_clients
    return jsonify(**delete_clients([ident]))

@app.post('/api/clients/bulk-delete')
@auth
def bulk_delete_clients():
    from client_actions import delete_clients
    data=body()
    return jsonify(**delete_clients(data.get('ids') if isinstance(data,dict) else None))

@app.post('/api/clients/bulk-update')
@auth
def bulk_update_clients():
    from client_actions import update_clients
    return jsonify(**update_clients(body()))

@app.post('/api/clients/add-version')
@auth
def add_version(): return jsonify(**versions.add(body()))

@app.get('/api/clients/version-bundle')
@auth
def version_bundle():
    import zipfile
    version=request.args.get('version')
    if version not in GENERATIONS: raise Problem('Choose a supported AmneziaWG generation')
    raw=request.args.get('ids','')
    if not re.fullmatch(r'[0-9]+(?:,[0-9]+){0,999}',raw): raise Problem('Select client IDs')
    with state.connection() as con:
        rows=versions.selected(con,{'ids':[int(s) for s in raw.split(',')]});out=io.BytesIO()
        with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as archive:
            for c in rows:
                choices=versions.options(con,c)
                v=next((v for v in choices if v['protocol']=='amneziawg' and v['version']==version and v['downloadable']),None)
                if not v: raise Problem('Requested generation is missing for a selected client',409)
                safe=re.sub(r'[^\w .-]','_',c['name']).strip('. ') or 'client'
                archive.writestr(str(c['id'])+'-'+safe+'-awg-'+version+'.conf',versions.configuration(con,c,v['id']))
    return app.response_class(out.getvalue(),mimetype='application/zip',headers={'Content-Disposition':'attachment; filename="amneziawg-'+version+'.zip"'})

@app.get('/api/clients/<int:ident>/config')
@auth
def config(ident):
    mode=request.args.get('mode','standard')
    with state.LOCK,state.connection() as con:
        c=client_by_id(con,ident); text=versions.configuration(con,c,number(request.args.get('variant',c['download_variant_id']),0,10**10),mode)
    prefix='az-client' if mode=='as' else 'client'
    return app.response_class(text,mimetype='text/plain',headers={'Content-Disposition':f'attachment; filename="{prefix}-{ident}.conf"'})

@app.get('/api/clients/<int:ident>/qr')
@auth
def qr(ident):
    import qrcode
    with state.LOCK,state.connection() as con:
        c=client_by_id(con,ident); text=versions.configuration(con,c,number(request.args.get('variant',c['download_variant_id']),0,10**10),request.args.get('mode','standard'))
    out=io.BytesIO()
    try:
        qrcode.make(text).save(out,format='PNG')
    except qrcode.exceptions.DataOverflowError:
        raise Problem('Configuration is too large for a QR code. Download the .conf instead.', 422)
    return app.response_class(out.getvalue(),mimetype='image/png')


@app.get('/api/as')
@auth
def as_settings():
    import as_profiles
    with state.connection() as con:
        return jsonify(policy=as_profiles.settings(con), status=as_profiles.export_status(con),
                       endpoints=sorted(as_profiles.endpoint_exclusions(con)))


@app.get('/api/as/catalog')
@auth
def as_catalog():
    return send_from_directory(Path(__file__).parent, 'as_catalog.json', mimetype='application/json')


@app.put('/api/as')
@auth
def as_save():
    import as_profiles
    policy=as_profiles.validate(body())
    with state.connection() as con:
        previous=state.value(con,'as_policy')
    categories=as_profiles.fetch_categories(policy) if policy['mode']!='off' else {}
    with state.LOCK,state.connection() as con:
        if state.value(con,'as_policy')!=previous:
            raise Problem('AZ policy changed during download. Reload it and try again.',409)
        if policy['mode']!='off':
            as_profiles.check_networks(con.execute('SELECT address FROM profiles'),
                                       state.value(con,'dns_internal'))
            if any(address in as_profiles.DNS for address in state.value(con,'dns_upstreams').replace(' ','').split(',')):
                raise Problem('Choose external upstreams for AZ DNS')
            state.put(con,'as_activated','1')
        state.put(con,'as_policy',json.dumps(policy))
        state.put(con,'as_categories',json.dumps(categories))
        state.audit(con,'AZ routing policy updated')
    return jsonify(ok=True)

@app.post('/api/import')
@auth
def import_client():
    # Existing client .conf can be adopted only with its original server identity.
    upload=request.files.get('file')
    if not upload: raise Problem('Choose a client .conf file')
    interface,peer=parse_config(upload.read(65537).decode('utf-8-sig'))
    with state.LOCK,state.connection() as con:
        p=profile_by_id(con,request.form.get('profile_id'))
        if peer['PublicKey']!=p['public_key']: raise Problem('Different server key. Import the original SERVER configuration first; replacing the client key would break migration.',409)
        for k in PARAMS:
            if interface.get(k)!=json.loads(p['params']).get(k): raise Problem('Obfuscation parameters do not match the server: '+k,409)
        address=ipaddress.ip_interface(interface.get('Address',''))
        if address.version!=4 or address.ip not in ipaddress.ip_interface(p['address']).network: raise Problem('Client address does not belong to this profile')
        private=interface['PrivateKey']; public=key(command(binary(p),'pubkey',input=private+'\n'))
        name=str(request.form.get('name') or upload.filename.rsplit('.',1)[0])[:30]
        if con.execute('SELECT 1 FROM clients WHERE public_key=? OR address=?',(public,str(address.ip)+'/32')).fetchone(): raise Problem('Client already exists',409)
        destination=endpoint(peer['Endpoint'])
        stored='[Interface]\n'+'\n'.join(k+' = '+v for k,v in interface.items())+'\n\n[Peer]\n'+'\n'.join(k+' = '+v for k,v in peer.items())+'\n'
        cur=con.execute('INSERT INTO clients(name,description,protocol,version,address,public_key,private_key,preshared_key,endpoint,created_at,profile_id,config) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
            (name,'Imported .conf',p['protocol'],p['version'],str(address.ip)+'/32',public,private,peer.get('PresharedKey',''),destination,int(time.time()),p['id'],stored))
        state.sync(con,p); state.audit(con,'Client imported: '+name)
    return jsonify(ok=True,id=cur.lastrowid),201

def migration_plan(con):
    import importer
    files=importer.read_uploads(request.files.getlist('files'))
    options={k:request.form.get(k,'') for k in ('mode','profile_id','server_file','endpoint')}
    plan,profile,entries=importer.build_plan(con,files,options)
    if options['mode']=='server':
        options['server_file']=plan.get('server_file',options['server_file']); options['profile_id']=''
    else: options['server_file']=''; options['endpoint']=''
    digest=hashlib.sha256(json.dumps([files,options,plan,importer.fingerprint(con)],sort_keys=True).encode()).hexdigest()
    token=hmac.new(str(app.secret_key).encode(),digest.encode(),hashlib.sha256).hexdigest()
    return plan,profile,entries,token

@app.post('/api/import/preview')
@auth
def import_preview():
    with state.LOCK,state.connection() as con:
        plan,_,_,token=migration_plan(con)
    return jsonify(**plan,token=token)

@app.post('/api/import/apply')
@auth
def import_apply():
    import importer
    with state.LOCK,state.connection() as con:
        plan,profile,entries,token=migration_plan(con)
        if not hmac.compare_digest(token,str(request.form.get('token',''))):
            raise Problem('Files or VPN state changed. Run preview again before importing.',409)
        result=importer.apply_plan(con,plan,profile,entries)
    return jsonify(**result),201

@app.patch('/api/settings')
@auth
def settings():
    data=body()
    updated={}
    with state.LOCK,state.connection() as con:
        import client_dns
        if any(name in data for name in client_dns.DEFAULTS):
            dns = client_dns.validate(client_dns.config(con) | {
                name: data[name] for name in client_dns.DEFAULTS if name in data
            }, [dict(row) for row in con.execute('SELECT * FROM profiles')])
            if state.value(con, 'as_activated') == '1':
                import as_profiles
                if dns['dns_internal'] in as_profiles.DNS or any(server in as_profiles.DNS for server in dns['dns_upstreams'].split(', ')):
                    raise Problem('These DNS addresses are reserved for AZ profiles')
            if dns['dns_internal'] and os.name == 'posix':
                if not shutil.which('dnsmasq'):
                    raise Problem('Install the internal DNS service with scripts/setup-dns.sh first', 503)
                command('systemctl', 'is-active', 'ac-dns.service')
                from dns_service import check_address
                check_address(dns['dns_internal'])
            for name, value in dns.items():
                state.put(con, name, value)
        if 'vpn_host' in data:
            from endpoints import change_host
            updated=change_host(con,data['vpn_host'])
        if 'language' in data:
            if data['language'] not in ('ru','en'): raise Problem('Unknown language')
            state.put(con,'language',data['language'])
        if data.get('password'):
            if not password_ok(str(data.get('current_password','')),state.value(con,'admin_password')): raise Problem('Invalid current password',403)
            if len(data['password'])<10: raise Problem('Password: at least 10 characters')
            state.put(con,'admin_password',hash_password(data['password'])); revision=secrets.token_hex(16)
            state.put(con,'auth_revision',revision); session['revision']=revision
        state.audit(con,'Panel settings updated')
    return jsonify(ok=True,endpoints_updated=updated)

@app.get('/api/backup')
@auth
def backup():
    import sqlite3
    memory=sqlite3.connect(':memory:')
    with state.connection() as con: con.backup(memory)
    data='\n'.join(memory.iterdump()); memory.close()
    # Includes all server/client private keys. Authenticated, no-store download only.
    return app.response_class(data,mimetype='application/sql',headers={'Content-Disposition':'attachment; filename="amnezia-control.sql"'})

@app.get('/api/backup/portable')
@auth
def portable_download():
    import portable_backup
    name = time.strftime('amnezia-control-%Y%m%d-%H%M%S.ac-backup.json', time.gmtime())
    return app.response_class(portable_backup.export(), mimetype='application/json',
                              headers={'Content-Disposition': f'attachment; filename="{name}"'})

@app.post('/api/restore/preview')
@auth
def portable_preview():
    import portable_backup
    data, digest = portable_backup.read(request.files.get('backup'))
    return jsonify(portable_backup.preview(data, digest))

@app.post('/api/restore')
@auth
def portable_restore():
    import portable_backup
    with state.connection() as con:
        if not password_ok(request.form.get('password', ''), state.value(con, 'admin_password')):
            raise Problem('Invalid current password', 403)
    data, digest = portable_backup.read(request.files.get('backup'))
    return jsonify(portable_backup.restore(data, digest, request.form.get('digest', '')))

@app.patch('/api/panel-access')
@auth
def access_settings():
    from manage import panel_address
    cfg=body();domain=host(cfg['domain']) if cfg.get('domain') else ''
    try: ip=str(ipaddress.ip_address(cfg.get('ip','')))
    except ValueError: raise Problem('Invalid public IP')
    port=number(cfg.get('port'),1024,65535)
    existing=Path('/etc/nginx/sites-available/amnezia-control')
    if existing.exists() and 'ssl_certificate' in existing.read_text():
        raise Problem('HTTPS is configured. Use panel-address.sh on the VPS to preserve your certificate setup.',409)
    panel_address(domain,port,ip)
    address=domain or ('['+ip+']' if ':' in ip else ip)
    return jsonify(ok=True,url=f'http://{address}:{port}')

@app.route('/',defaults={'path':''})
@app.route('/<path:path>')
def spa(path):
    if path.startswith('api/'): abort(404)
    # Public content is an explicit allowlist. Never expose panel source or backup
    # files to a guest merely because they exist in the static directory.
    public={'index.html','public.css','public.js','public-icon.svg'}
    # Home screen launchers can fetch PNGs outside the browser session.
    public.update({'site-180.png','site-192.png','site-512.png','site.webmanifest',
                   'account-180.png','account-192.png','account-512.png'})
    if path in public: return send_from_directory(DIST,path)
    with state.connection() as con:
        valid=bool(session.get('user') and session.get('revision','0')==state.value(con,'auth_revision','0'))
    if not path: return send_from_directory(DIST,'panel.html' if valid else 'index.html')
    if path=='favicon.ico' and not valid: return send_from_directory(DIST,'public-icon.svg')
    if path in {'panel.html','app.js','styles.css','favicon.ico','favicon.svg','account.webmanifest'}:
        if not valid: raise Problem('Please sign in',401)
        return send_from_directory(DIST,path)
    abort(404)

def monitor():
    while True:
        try: state.refresh()
        except Exception as e: app.logger.error('Reconciliation failed (%s)',type(e).__name__)
        time.sleep(10)

def start():
    state.initialize()
    try:
        import traffic
        traffic.initialize()
    except Exception:
        app.logger.warning('Traffic statistics unavailable; VPN is unaffected')
    threading.Thread(target=monitor,daemon=True).start()
    from waitress import serve
    serve(app,host='127.0.0.1',port=int(os.environ.get('PORT','8090')),threads=4)

if __name__=='__main__': start()
