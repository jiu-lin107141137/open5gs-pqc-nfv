import pytest
import json
from types import SimpleNamespace
from distributed_qkdn.clients.chat import channel_update as module
from distributed_qkdn.config.quantum import parameters

from distributed_qkdn.clients.chat.channel_update import agreement, validate_round, ChannelCheckError


def test_agreement_requires_same_endpoint_versions_and_unblocked_state():
    record={'mode':'running','pending':None,'blocked':False,'version':2,'parameters':{'loss_probability':.25}}
    reports={'controller':{'desired_links':{'AB':dict(record)}},
             'A':{'link_control':{'AB':dict(record)}},'B':{'link_control':{'AB':dict(record)}}}
    assert agreement(reports,'controller','AB',('A','B'))==record
    reports['B']['link_control']['AB']['version']=1
    with pytest.raises(ChannelCheckError): agreement(reports,'controller','AB',('A','B'))


@pytest.mark.parametrize('phase,result',[
    ('loss',{'state':'complete','kma_state':'available','detected_bits':3072,'raw_bits':4096}),
    ('noise',{'state':'aborted','reason':'qber','estimated_qber':.49}),
    ('complete_loss',{'state':'aborted','reason':'insufficient_sifted_bits','detected_bits':0})])
def test_round_validation_checks_version_and_measured_outcomes(phase,result):
    validate_round({**result,'configuration_version':3},phase,3,.11)
    with pytest.raises(ChannelCheckError): validate_round({**result,'configuration_version':2},phase,3,.11)
    with pytest.raises(ChannelCheckError): validate_round({'state':'idle','configuration_version':3},phase,3,.11)


@pytest.mark.parametrize('fail_noise',[False,True])
def test_live_check_restores_original_policy_on_success_and_failure(tmp_path,monkeypatch,fail_noise):
    folder=tmp_path/'deployment/bundles/manager-controller'
    folder.mkdir(parents=True)
    compose=tmp_path/'deployment/compose.json'
    compose.write_text('{}')
    (folder/'deployment.json').write_text(json.dumps({'controller':{'id':'controller'},
        'nodes':[{'id':n} for n in 'ABC'],'links':[{'id':'AB','tx':'A','rx':'B'}]}))
    root=tmp_path/'chat'
    for name,peer in [('alice','SAE-C'),('bob','SAE-A')]:
        (root/name).mkdir(parents=True)
        (root/name/'chat.json').write_text(json.dumps({'compose':str(compose),'peer_sae':peer}))
    original=parameters({'loss_probability':.01,'noise_probability':.02})
    record={'mode':'running','pending':None,'blocked':False,'version':1,'parameters':dict(original)}
    configurations=[]
    def docker(command,**kwargs):
        if 'status' in command:
            reports=[{'target':'controller','result':{'desired_links':{'AB':record}}}]
            reports += [{'target':n,'result':{'link_control':{'AB':record}}} for n in 'ABC']
            text='\n'.join(json.dumps(r) for r in reports)
        elif 'configure' in command:
            patch=json.loads(command[-1])
            configurations.append(patch)
            record.update(version=record['version']+1,parameters=patch)
            text='{}'
        elif 'run-link' in command:
            p=record['parameters']
            result={'configuration_version':record['version'],'session':'test-session'}
            if p['loss_probability']==1:
                result.update(state='aborted',reason='insufficient_sifted_bits',detected_bits=0)
            elif p['noise_probability']==1:
                result.update(state='aborted',reason='qber',estimated_qber=0 if fail_noise else .5)
            else:
                result.update(state='complete',kma_state='available',detected_bits=3072,raw_bits=4096)
            text=json.dumps({'result':result})
        else: text='0'
        return SimpleNamespace(returncode=0,stdout=text)
    parties={}
    class Party:
        def __init__(self,path,notify):
            self.name,self.notify,self.closed=path.name,notify,False
            parties[self.name]=self
        def start(self): pass
        def close(self): self.closed=True
        def send(self,text): parties['bob' if self.name=='alice' else 'alice'].notify(text)
    monkeypatch.setattr(module.subprocess,'run',docker)
    monkeypatch.setattr(module,'ChatParty',Party)
    if fail_noise:
        with pytest.raises(ChannelCheckError,match='QBER'): module.check_channel_update(root)
    else:
        module.check_channel_update(root)
    assert record['parameters']==original
    assert configurations[-1]==original
    assert record['version']>1
    assert all(p.closed for p in parties.values())
