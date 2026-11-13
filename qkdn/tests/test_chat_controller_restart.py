import json
from types import SimpleNamespace

import pytest

from distributed_qkdn.clients.chat import controller_restart as module
from distributed_qkdn.clients.chat.client import KeyDeliveryError


@pytest.mark.parametrize('interrupt', [False, True])
def test_controller_restart_preserves_nodes_and_cleans_up(tmp_path,monkeypatch,interrupt):
    deployment=tmp_path/'deployment'
    (deployment/'bundles/manager-controller').mkdir(parents=True)
    compose=deployment/'compose.json'
    compose.write_text('{}')
    (deployment/'bundles/manager-controller/deployment.json').write_text(json.dumps({
        'controller':{'id':'controller'}, 'nodes':[{'id':n} for n in 'ABC'],
        'links':[{'id':'AB','tx':'A','rx':'B'},{'id':'BC','tx':'B','rx':'C'}]}))
    root=tmp_path/'chat'
    for name,sae in [('alice','a'),('bob','c')]:
        (root/name).mkdir(parents=True)
        (root/name/'chat.json').write_text(json.dumps({'compose':str(compose),'sae_service':'sae-sae-'+sae}))
    state={'online':True,'boot':'manager-1','completed':0}
    operations,sent,parties=[],[],{}
    desired={link:{'mode':'running','pending':None,'blocked':False,'version':1} for link in ('AB','BC')}
    def docker(command,**kwargs):
        args=command[4:]
        operations.append(args)
        if args==['stop','manager']:
            state['online']=False
            if interrupt: raise KeyboardInterrupt
        if args==['start','manager']:
            state.update(online=True,boot='manager-2')
        if args[-1]=='status':
            state['completed']+=1
            reports=[{'target':'controller','result':{'boot':state['boot'],'desired_links':desired,
                'generation':{'links':{link:{'completed':state['completed'],'state':'waiting'} for link in desired}}}}]
            reports += [{'target':n,'result':{'boot':'node-'+n}} for n in 'ABC']
            return SimpleNamespace(returncode=0,stdout='\n'.join(json.dumps(r) for r in reports))
        return SimpleNamespace(returncode=0,stdout='{}')
    class Keys:
        def request(self,operation,ident=None):
            if not state['online']: raise KeyDeliveryError('manager offline')
            return 'id',b'x'*32
    class Party:
        def __init__(self,path,notify):
            self.name,self.notify,self.closed=path.name,notify,False
            self.keys=Keys()
            parties[self.name]=self
        def start(self): pass
        def close(self): self.closed=True
        def send(self,text):
            sent.append(text)
            self.keys.request('get')
            parties['bob' if self.name=='alice' else 'alice'].notify(text)
    monkeypatch.setattr(module.subprocess,'run',docker)
    monkeypatch.setattr(module,'ChatParty',Party)
    if interrupt:
        with pytest.raises(KeyboardInterrupt): module.check_controller_restart(root)
    else:
        module.check_controller_restart(root)
        assert len(sent)==12 and len(set(sent))==12
    assert state['online']
    assert operations.count(['stop','manager'])==1
    assert operations.count(['start','manager'])==1
    assert ['up','-d','--no-deps','--force-recreate','dashboard'] in operations
    assert all(p.closed for p in parties.values())


def test_status_parser_reads_each_deployment():
    result=module.manager_status('{"target":"controller","result":{"boot":"m"}}\n'
                                 '{"target":"A","result":{"boot":"a"}}\n')
    assert result['controller']['boot']=='m' and result['A']['boot']=='a'
