"""Provision Semaphore's single private, stoppable Spot inference worker."""
import argparse
import base64
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex
import subprocess as sp
import time
from urllib.request import urlretrieve

from metadata_gpu_batch import HOME, MODEL, PORT, WEIGHTS, digest
from metadata_profile_worker_controller import WORKER_ID, remote, worker_connection

ROOT = Path(__file__).resolve().parent
ADMIN = Path.home() / '.ssh/semaphore-metadata-gpu-admin'
KNOWN_HOSTS = ADMIN.with_name('semaphore-metadata-gpu-known-hosts')
KNOWN_INSTANCE = KNOWN_HOSTS.with_suffix('.instance')
GPU_HOME = '/home/ubuntu/semaphore-metadata'
GPU_NAME = 'semaphore-metadata-spot'
MODEL_FILE = 'Qwen3.5-4B-UD-Q4_K_XL.gguf'
CUDA_PACKAGE = 'llama-b12248-bin-ubuntu-cuda-12.8-x64.tar.gz'
CUDA_SHA = '508214544c8e36c2a2a614254231524a10a0857a8a025f7e4be1f437defae0ef'
CUDA_LIB_PACKAGE = 'cudart-llama-b12248-bin-ubuntu-cuda-12.8-x64.tar.gz'
CUDA_LIB_SHA = 'ad244917cc8701d0fa517d6500dafd55bb74e29f26fb3a051ef31c8eed1cb90d'
CUDA_LIB_DIR = CUDA_LIB_PACKAGE.removesuffix('.tar.gz')
GPU_STATE = HOME / 'gpu-metadata'
SOURCE_IP = '172.31.44.203'
CONTROLLER_IP = '172.31.47.178'
VPC = 'vpc-08fd8921e81db0a60'
SPOT_QUOTA = 'L-3819A6DF'
AMI = 'ami-01361368f5691f020'
SPOT_PRICE = '0.8048'


def aws(service, *args, check=True):
    result = sp.run(['aws',service,*args,'--region','us-east-1','--output','json','--no-cli-pager'],
                    capture_output=True,text=True,timeout=35,env={**os.environ,'AWS_MAX_ATTEMPTS':'1'})
    if result.returncode and check:
        raise RuntimeError(result.stderr.strip())
    return json.loads(result.stdout or '{}') if not result.returncode else result.stderr.strip()


def install_semaphore(ssh):
    path = str(GPU_STATE)
    remote(ssh,['install','-d','-m','700',path],check=True,timeout=10)
    code = HOME/'v11-replay-2026-12-02/data-collection-processing'
    packages = ':'.join(map(str,(code, HOME/'runtime/packages', HOME/'v11-replay-2026-12-02/parser-packages',
                                 HOME/'hybrid/packages', HOME/'hybrid/nlp')))
    wrapper = f'''#!/bin/sh
export LD_LIBRARY_PATH={HOME}/runtime/lib64
export PYTHONPATH={packages}
exec {HOME}/runtime/bin/python3.12 {path}/metadata_gpu_batch.py "$@"
'''
    for name,content,mode in (('metadata_gpu_batch.py',(ROOT/'metadata_gpu_batch.py').read_bytes(),'600'),
                              ('submit',wrapper.encode(),'700')):
        target=f'{path}/{name}'
        remote(ssh,['tee',target+'.part'],input=content,stdout=sp.DEVNULL,check=True,timeout=10)
        remote(ssh,['chmod',mode,target+'.part'],check=True,timeout=10)
        remote(ssh,['mv','--',target+'.part',target],check=True,timeout=10)
    remote(ssh,[f'{path}/submit','--help'],check=True,timeout=12)


def start_stopped_spot(worker):
    instance_id=worker['InstanceId']
    request_id=worker['SpotInstanceRequestId']
    for attempt in range(30):
        started=aws('ec2','start-instances','--instance-ids',instance_id,check=False)
        if isinstance(started,dict):
            return
        if 'IncorrectSpotRequestState' not in started:
            raise RuntimeError(started)
        request=aws('ec2','describe-spot-instance-requests','--spot-instance-request-ids',request_id)['SpotInstanceRequests'][0]
        if request['Status']['Code']!='marked-for-stop':
            raise RuntimeError(f"{started} Spot request status: {request['Status']['Code']}")
        if attempt==0:
            print('Waiting for EC2 to finish the persistent Spot stop before restart.',flush=True)
        time.sleep(10)
    raise RuntimeError('EC2 reports the instance stopped, but the persistent Spot request is still marked for stop.')


def running_or_launch():
    found=aws('ec2','describe-instances','--filters',f'Name=tag:Name,Values={GPU_NAME}',
              'Name=instance-state-name,Values=pending,running,stopping,stopped')['Reservations']
    workers=[i for reservation in found for i in reservation['Instances']]
    if len(workers)>1:
        raise ValueError('More than one Semaphore Spot worker has the same name')
    if workers:
        worker=workers[0]
        if (worker['InstanceType']!='g6.xlarge' or worker.get('InstanceLifecycle')!='spot'
                or worker.get('PublicIpAddress') or worker['VpcId']!=VPC):
            raise ValueError('The tagged worker does not match the private g6.xlarge Spot contract')
        for _ in range(90):
            if worker['State']['Name']!='stopping':
                break
            time.sleep(5)
            worker=aws('ec2','describe-instances','--instance-ids',worker['InstanceId'])['Reservations'][0]['Instances'][0]
        if worker['State']['Name']=='stopping':
            raise ValueError('EC2 is still stopping the existing Spot worker.')
        if worker['State']['Name']=='stopped':
            start_stopped_spot(worker)
        return worker

    quota=aws('service-quotas','get-service-quota','--service-code','ec2','--quota-code',SPOT_QUOTA)['Quota']['Value']
    if quota<4:
        raise ValueError(f'AWS G-family Spot quota is {quota:g} vCPUs. The requested g6.xlarge requires 4.')
    groups=aws('ec2','describe-security-groups','--filters',f'Name=vpc-id,Values={VPC}',
               'Name=group-name,Values=semaphore-metadata-spot-private')['SecurityGroups']
    group,=groups
    expected = {f'{address}/32' for address in (SOURCE_IP,CONTROLLER_IP)}
    allowed=set()
    for rule in group['IpPermissions']:
        if (rule['IpProtocol'],rule.get('FromPort'),rule.get('ToPort'))!=('tcp',22,22) or any(
                rule.get(key) for key in ('Ipv6Ranges','UserIdGroupPairs','PrefixListIds')):
            raise ValueError('The GPU security group allows additional network access')
        allowed.update(item['CidrIp'] for item in rule['IpRanges'])
    if allowed!=expected:
        raise ValueError('The GPU security group must limit SSH to Semaphore and its controller')

    if not ADMIN.is_file():
        sp.run(['ssh-keygen','-q','-t','ed25519','-N','','-f',str(ADMIN)],check=True,timeout=10)
    userdata='#cloud-config\n'+json.dumps({
        'ssh_authorized_keys':[ADMIN.with_suffix('.pub').read_text().strip()],
        'runcmd':[['sh','-c','ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub >/dev/console']],
    })
    spot={'MarketType':'spot','SpotOptions':{'SpotInstanceType':'persistent','InstanceInterruptionBehavior':'stop','MaxPrice':SPOT_PRICE}}
    subnets=aws('ec2','describe-subnets','--filters',f'Name=vpc-id,Values={VPC}')['Subnets']
    for suffix in 'dfabc':
        zone='us-east-1'+suffix
        subnet=next((s for s in subnets if s['AvailabilityZone']==zone and s['AvailableIpAddressCount']>1),None)
        if not subnet:
            continue
        network=[{'DeviceIndex':0,'SubnetId':subnet['SubnetId'],'Groups':[group['GroupId']],'AssociatePublicIpAddress':False}]
        result=aws('ec2','run-instances','--client-token',f'semaphore-gpu-ubuntu-20261213-{suffix}',
                   '--count','1','--image-id',AMI,'--instance-type','g6.xlarge','--user-data',userdata,
                   '--network-interfaces',json.dumps(network),'--instance-market-options',json.dumps(spot),
                   '--metadata-options','HttpTokens=required,HttpEndpoint=enabled',
                   '--block-device-mappings','[{"DeviceName":"/dev/sda1","Ebs":{"Encrypted":true,"VolumeType":"gp3","DeleteOnTermination":true}}]',
                   '--tag-specifications',f'ResourceType=instance,Tags=[{{Key=Name,Value={GPU_NAME}}},{{Key=Project,Value=Semaphore}},{{Key=Replaces,Value=i-087c6d18a68c3f92e}}]',
                   check=False)
        if isinstance(result,dict):
            return result['Instances'][0]
        if not any(code in result for code in ('InsufficientInstanceCapacity','Unsupported','SpotMaxPriceTooLow')):
            raise RuntimeError(result)
        print(f'{zone} launch declined: {result}',flush=True)
    raise ValueError('No eligible subnet provided g6.xlarge Spot capacity under the price ceiling.')


def trusted_host(worker):
    host=worker['PrivateIpAddress']
    if (KNOWN_INSTANCE.is_file() and KNOWN_INSTANCE.read_text().strip()==worker['InstanceId'] and KNOWN_HOSTS.is_file()):
        previous=KNOWN_HOSTS.read_text().strip().split()
        if len(previous)==3 and previous[:2]==[host,'ssh-ed25519']:
            return ' '.join(previous)+'\n'
    for _ in range(30):
        key=sp.run(['ssh-keyscan','-T','2','-t','ed25519',host],capture_output=True,text=True,timeout=5).stdout.strip()
        if key:
            blob=base64.b64decode(key.split()[2],validate=True)
            fingerprint='SHA256:'+base64.b64encode(sha256(blob).digest()).decode().rstrip('=')
            raw=aws('ec2','get-console-output','--latest','--instance-id',worker['InstanceId']).get('Output','')
            try:
                raw += '\n'+base64.b64decode(raw).decode(errors='replace')
            except ValueError:
                pass
            if re.search(re.escape(fingerprint)+r'(?![A-Za-z0-9+/])',raw):
                return key+'\n'
        time.sleep(5)
    raise ValueError('The GPU SSH host key could not be verified against EC2 console output.')


@contextmanager
def gpu_connection(worker, key):
    KNOWN_HOSTS.write_text(key)
    KNOWN_HOSTS.chmod(0o600)
    KNOWN_INSTANCE.write_text(worker['InstanceId']+'\n')
    KNOWN_INSTANCE.chmod(0o600)
    socket=ADMIN.with_name('semaphore-metadata-gpu-control')
    command=['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','-o','IdentitiesOnly=yes',
             '-o','StrictHostKeyChecking=yes','-o',f'UserKnownHostsFile={KNOWN_HOSTS}',
             '-i',str(ADMIN),'-S',str(socket),'ubuntu@'+worker['PrivateIpAddress']]
    for attempt in range(30):
        connected=sp.run([*command[:-1],'-MfN',command[-1]],capture_output=True,text=True,timeout=15)
        if connected.returncode==0:
            break
        if 'Host key verification failed' in connected.stderr or 'REMOTE HOST IDENTIFICATION HAS CHANGED' in connected.stderr:
            raise ValueError('The Spot worker SSH host key changed.')
        if attempt==29:
            raise ValueError(f'The Spot worker SSH service did not become ready: {connected.stderr.strip()}')
        time.sleep(5)
    try:
        yield lambda args,**kw: sp.run([*command,shlex.join(args)],check=True,**kw)
    finally:
        sp.run([*command[:-1],'-O','exit',command[-1]],check=False,stderr=sp.DEVNULL,timeout=10)


def install_package(gpu, archive, directory, checksum, required_file):
    runtime=f'{GPU_HOME}/{directory}'
    marker=f'{runtime}/.archive-sha256'
    ready=gpu(['bash','-c',f'if test -f {marker}; then cat {marker}; fi'],
              capture_output=True,text=True,timeout=10).stdout.strip()
    if ready != checksum:
        install_runtime = f'''set -eu
stage=$(mktemp -d {GPU_HOME}/runtime.XXXXXXXX)
trap 'rm -rf -- "$stage"' EXIT
tar xzf - -C "$stage"
test -s "$stage/{directory}/{required_file}"
printf '%s\n' {checksum} >"$stage/{directory}/.archive-sha256"
if test -e {runtime}; then mv {runtime} "$stage/previous"; fi
mv "$stage/{directory}" {runtime}
'''
        with archive.open('rb') as payload:
            gpu(['bash','-c',install_runtime],stdin=payload,timeout=180)


def install_gpu(cpu, gpu, worker, key, archive, cuda_archive):
    gpu(['install','-d','-m','700',GPU_HOME],timeout=12)
    gpu(['sudo','-n','nvidia-smi','-L'],timeout=20)
    install_package(gpu,archive,'llama-b12248',CUDA_SHA,'llama-server')
    install_package(gpu,cuda_archive,CUDA_LIB_DIR,CUDA_LIB_SHA,'libcudart.so.12')
    libraries=f'{GPU_HOME}/llama-b12248:{GPU_HOME}/{CUDA_LIB_DIR}'
    deps=gpu(['env',f'LD_LIBRARY_PATH={libraries}','ldd',f'{GPU_HOME}/llama-b12248/libggml-cuda.so'],
             capture_output=True,text=True,timeout=15).stdout
    if 'not found' in deps:
        raise ValueError(f'CUDA backend dependencies are unresolved:\n{deps}')
    devices=gpu(['env',f'LD_LIBRARY_PATH={libraries}',f'{GPU_HOME}/llama-b12248/llama-server','--list-devices'],
                capture_output=True,text=True,timeout=25)
    if not re.search(r'CUDA0.*NVIDIA L4',devices.stdout+devices.stderr):
        raise ValueError('The inference binary could not select the NVIDIA L4 as CUDA0.')
    target=f'{GPU_HOME}/{MODEL_FILE}'
    check=f"printf '%s  %s\n' {WEIGHTS} {target} | sha256sum -c --status"
    install_model=f'''set -eu
cat >{target}.part
printf '%s  %s\n' {WEIGHTS} {target}.part | sha256sum -c -
mv -f {target}.part {target}
'''
    # Avoid copying model weights to the controller's disk.
    present=gpu(['bash','-c',f'if test -f {target} && ({check}); then printf yes; fi'],
                capture_output=True,text=True,timeout=90)
    if not present.stdout:
        with sp.Popen([*cpu,f'test "$(cat /sys/devices/virtual/dmi/id/board_asset_tag)" = {WORKER_ID} && cat {HOME}/models/{MODEL_FILE}'],stdout=sp.PIPE) as source:
            gpu(['bash','-c',install_model],stdin=source.stdout,timeout=360)
            if source.wait(timeout=10):
                raise ValueError('Could not transfer the checked model from Semaphore')
    gpu(['sha256sum','-c','-'],input=f'{WEIGHTS}  {target}\n',text=True,timeout=90)
    unit=f'''[Unit]
Description=Semaphore private metadata inference
After=network.target

[Service]
User=ubuntu
WorkingDirectory={GPU_HOME}
Environment=LD_LIBRARY_PATH={libraries}
ExecStartPre=/usr/bin/nvidia-smi -L
ExecStart={GPU_HOME}/llama-b12248/llama-server -m {target} --host 127.0.0.1 --port {PORT} --alias {MODEL} --ctx-size 24576 --parallel 2 --device CUDA0 -ngl all --cont-batching --jinja
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=full
UMask=0077

[Install]
WantedBy=multi-user.target
'''
    gpu(['sudo','-n','tee','/etc/systemd/system/semaphore-metadata-llama.service'],input=unit,text=True,stdout=sp.DEVNULL,timeout=10)
    gpu(['sudo','-n','systemctl','daemon-reload'],timeout=15)
    gpu(['sudo','-n','systemctl','enable','semaphore-metadata-llama.service'],timeout=20)
    gpu(['sudo','-n','systemctl','restart','semaphore-metadata-llama.service'],timeout=50)

    local_key=str(GPU_STATE/'submit-key')
    remote(cpu,['bash','-c',f'test -f {local_key} || ssh-keygen -q -t ed25519 -N "" -f {local_key}'],check=True,timeout=10)
    public=remote(cpu,['cat',local_key+'.pub'],capture_output=True,text=True,check=True,timeout=10).stdout.strip()
    if not re.fullmatch(r'ssh-ed25519 [A-Za-z0-9+/=]+(?: [^\r\n]+)?',public):
        raise ValueError('Unexpected Semaphore submission key')
    sshd='''Match User semaphore-submit
    AllowTcpForwarding local
    PermitOpen 127.0.0.1:18087
    ForceCommand /bin/false
    PasswordAuthentication no
    X11Forwarding no
    PermitTTY no
Match all
'''
    gpu(['sudo','-n','bash','-c','id semaphore-submit >/dev/null 2>&1 || useradd -m -s /bin/bash semaphore-submit'],timeout=10)
    dest='/home/semaphore-submit/.ssh'
    gpu(['sudo','-n','install','-d','-m','700','-o','semaphore-submit','-g','semaphore-submit',dest],timeout=10)
    gpu(['sudo','-n','tee',dest+'/authorized_keys'],
        input=f'from="{SOURCE_IP}",restrict,port-forwarding,permitopen="127.0.0.1:{PORT}" {public}\n',
        text=True,stdout=sp.DEVNULL,timeout=10)
    gpu(['sudo','-n','chown','semaphore-submit:semaphore-submit',dest+'/authorized_keys'],timeout=10)
    gpu(['sudo','-n','chmod','600',dest+'/authorized_keys'],timeout=10)
    gpu(['sudo','-n','tee','/etc/ssh/sshd_config.d/90-semaphore-submit.conf'],input=sshd,text=True,stdout=sp.DEVNULL,timeout=10)
    gpu(['sudo','-n','sshd','-t'],timeout=10)
    gpu(['sudo','-n','systemctl','reload','ssh.service'],timeout=12)
    config=f'''Host metadata-gpu
    HostName {worker['PrivateIpAddress']}
    User semaphore-submit
    IdentityFile {local_key}
    IdentitiesOnly yes
    UserKnownHostsFile {GPU_STATE}/known_hosts
    StrictHostKeyChecking yes
    BatchMode yes
    ExitOnForwardFailure yes
    ConnectTimeout 8
    ServerAliveInterval 10
    ServerAliveCountMax 2
'''
    for name,contents in (('ssh.conf',config),('known_hosts',key)):
        file=str(GPU_STATE/name)
        remote(cpu,['tee',file],input=contents,text=True,stdout=sp.DEVNULL,check=True,timeout=10)
        remote(cpu,['chmod','600',file],check=True,timeout=10)
    gpu(['bash','-c',f'for n in $(seq 1 240); do curl -fsS http://127.0.0.1:{PORT}/health 2>/dev/null && exit; sleep 2; done; exit 1'],timeout=490)
    logs = gpu(['sudo','-n','journalctl','-u','semaphore-metadata-llama.service','-b','-n','250','--no-pager'],
               capture_output=True,text=True,timeout=10).stdout
    layers = list(re.finditer(r'offloaded\s+(\d+)/(\d+) layers to GPU',logs,re.I))
    if layers:
        if int(layers[-1][1]) < 1 or layers[-1][1] != layers[-1][2]:
            raise ValueError('llama.cpp reported partial GPU offload.')
        print(layers[-1][0],flush=True)
    pid=gpu(['systemctl','show','-p','MainPID','--value','semaphore-metadata-llama.service'],
            capture_output=True,text=True,timeout=10).stdout.strip()
    allocations=gpu(['nvidia-smi','--query-compute-apps=pid,used_gpu_memory','--format=csv,noheader,nounits'],
                    capture_output=True,text=True,timeout=15).stdout.splitlines()
    used=0
    for line in allocations:
        process,_,memory=line.partition(',')
        if process.strip()==pid and memory.strip().isdecimal():
            used=int(memory.strip())
    if used<2500:
        raise ValueError(f'The healthy model process allocated only {used} MiB on the NVIDIA L4.')
    print(f'CUDA0 NVIDIA L4 allocation for the inference process: {used} MiB',flush=True)


def verify_submission(cpu):
    row={'id':'gpu-smoke-chunk','observation_id':'gpu-smoke-manufacturing','source_key':'semaphore-smoke',
         'page':1,'start':0,'text':'Redwood Motion manufactures electric traction motors in Ohio. Its Ohio plant shipped 240 motors to bus manufacturers last quarter.'}
    path=str(GPU_STATE/'smoke.jsonl')
    remote(cpu,['tee',path],input=json.dumps(row)+'\n',text=True,stdout=sp.DEVNULL,check=True,timeout=10)
    smoke=GPU_STATE/'smoke'
    for _ in range(2):
        remote(cpu,[str(GPU_STATE/'submit'),path,str(smoke),'--profile','passage'],check=True,timeout=180)
    answer=remote(cpu,['cat',str(smoke/'results.jsonl')],capture_output=True,text=True,check=True,timeout=10).stdout
    result=json.loads(answer)['result']
    if result['status']!='candidate' or not (result['triples'] or result['sector_classifications']):
        raise ValueError('The GPU smoke result did not contain a validated metadata candidate')
    print('Verified Semaphore submission, anchored metadata output, and checkpoint reuse.',flush=True)


def runtime_archive(path, name, checksum):
    if not path.is_file():
        path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        partial=path.with_suffix('.part')
        try:
            urlretrieve(f'https://github.com/ggml-org/llama.cpp/releases/download/b12248/{name}',partial)
            if digest(partial)!=checksum:
                raise ValueError(f'{name} failed checksum verification.')
            partial.replace(path)
        finally:
            partial.unlink(missing_ok=True)
    if digest(path)!=checksum:
        raise ValueError(f'{path.name} failed checksum verification.')
    return path


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--semaphore-only',action='store_true',help='Install the submitter without starting EC2 capacity')
    parser.add_argument('--runtime',type=Path,default=Path('/tmp/semaphore-gpu-runtime')/CUDA_PACKAGE)
    parser.add_argument('--cuda-runtime',type=Path,default=Path('/tmp/semaphore-gpu-runtime')/'cudart-b12248-cuda.tar.gz')
    args=parser.parse_args()
    with worker_connection() as cpu:
        install_semaphore(cpu)
        if args.semaphore_only:
            return
        archive=runtime_archive(args.runtime,CUDA_PACKAGE,CUDA_SHA)
        cuda_archive=runtime_archive(args.cuda_runtime,CUDA_LIB_PACKAGE,CUDA_LIB_SHA)
        worker=running_or_launch()
        print(f"Provisioning {worker['InstanceId']} in {worker['Placement']['AvailabilityZone']}",flush=True)
        try:
            key=trusted_host(worker)
            with gpu_connection(worker,key) as gpu:
                install_gpu(cpu,gpu,worker,key,archive,cuda_archive)
            verify_submission(cpu)
        finally:
            aws('ec2','stop-instances','--instance-ids',worker['InstanceId'])
            print(f"Requested stop for GPU worker {worker['InstanceId']}",flush=True)


if __name__=='__main__':
    main()
