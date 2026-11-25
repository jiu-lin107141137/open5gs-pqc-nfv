#!/usr/bin/python3 -I
"""Single-point IPv4 SBI capture and length accounting; no payload decryption."""
import argparse
import csv
import datetime as dt
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import signal
import struct
import subprocess
import time

SBI_NAMES='nrf amf smf ausf udm udr pcf nssf bsf'.split()
SNAPLEN=96

def utc_ns(ns):
    seconds,fraction=divmod(ns,10**9)
    return dt.datetime.fromtimestamp(seconds,dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')+f'.{fraction:09d}Z'

def time_ns(text):
    match=re.fullmatch(r'(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(?:Z|\+00:00)',text)
    if not match:raise ValueError('Expected UTC time')
    seconds=int(dt.datetime.fromisoformat(match[1]+'+00:00').timestamp())
    return seconds*10**9+int((match[2] or '').ljust(9,'0'))

def nf_mapping(inspected):
    mapping={}
    for item in inspected:
        name=item['Name'].lstrip('/')
        if name in SBI_NAMES:
            addr=item['NetworkSettings']['Networks']['open5gs']['IPAddress']
            if ipaddress.ip_address(addr).version!=4:raise ValueError('Only IPv4 SBI is supported')
            mapping[name]=addr
    if set(mapping)!=set(SBI_NAMES) or len(set(mapping.values()))!=9:raise ValueError('Expected nine unique SBI NF IPv4 addresses')
    return mapping

def capture_filter(mapping):
    ips=sorted(str(ipaddress.IPv4Address(x)) for x in mapping.values())
    return 'ip and tcp and ('+' or '.join('src host '+x for x in ips)+') and ('+\
           ' or '.join('dst host '+x for x in ips)+') and (ip[12:4] != ip[16:4])'

def read_pcap(path):
    """Yield ns timestamp, captured bytes, linktype, original frame length."""
    with Path(path).open('rb') as f:
        header=f.read(24)
        if len(header)!=24:raise ValueError('Missing pcap global header')
        formats={b'\xd4\xc3\xb2\xa1':('<',1000),b'\xa1\xb2\xc3\xd4':('>',1000),
                 b'\x4d\x3c\xb2\xa1':('<',1),b'\xa1\xb2\x3c\x4d':('>',1)}
        if header[:4] not in formats:raise ValueError('Expected classic pcap')
        endian,multiplier=formats[header[:4]]
        major,minor,zone,sigfigs,snaplen,linktype=struct.unpack(endian+'HHIIII',header[4:])
        if (major,minor)!=(2,4) or not 0<snaplen<=262144:raise ValueError('Unsupported pcap header')
        linktype &= 0xffff
        if linktype not in (1,113,276):raise ValueError('Unsupported pcap linktype '+str(linktype))
        while True:
            h=f.read(16)
            if not h:return
            if len(h)!=16:raise ValueError('Truncated pcap record header')
            seconds,fraction,length,original=struct.unpack(endian+'IIII',h)
            if length>snaplen or original<length or fraction*multiplier>=10**9:raise ValueError('Invalid pcap record lengths/time')
            packet=f.read(length)
            if len(packet)!=length:raise ValueError('Truncated pcap record')
            yield seconds*10**9+fraction*multiplier,packet,linktype,original

def decode_packet(packet,linktype,mapping):
    if linktype==1:
        if len(packet)<14:raise ValueError('Truncated Ethernet header')
        offset=14;protocol=struct.unpack_from('!H',packet,12)[0]
        while protocol in (0x8100,0x88a8):
            if len(packet)<offset+4:raise ValueError('Truncated VLAN header')
            protocol=struct.unpack_from('!H',packet,offset+2)[0];offset+=4
    elif linktype==113:
        if len(packet)<16:raise ValueError('Truncated Linux SLL header')
        offset=16;protocol=struct.unpack_from('!H',packet,14)[0]
    elif linktype==276:
        if len(packet)<20:raise ValueError('Truncated Linux SLL2 header')
        offset=20;protocol=struct.unpack_from('!H',packet,0)[0]
    else:raise ValueError('Unsupported linktype')
    if protocol!=0x0800:return None
    if len(packet)<offset+20:raise ValueError('Truncated IPv4 header')
    first,_,total,_,fragment,_,proto=struct.unpack_from('!BBHHHBB',packet,offset)
    ihl=(first & 15)*4
    if first>>4!=4 or ihl<20 or total<ihl or len(packet)<offset+ihl:raise ValueError('Invalid IPv4 header')
    if proto!=6:return None
    reverse={ip:name for name,ip in mapping.items()}
    src=str(ipaddress.IPv4Address(packet[offset+12:offset+16]))
    dst=str(ipaddress.IPv4Address(packet[offset+16:offset+20]))
    if src not in reverse or dst not in reverse or src==dst:return None
    payload=None
    if not fragment & 0x3fff:
        if len(packet)<offset+ihl+13:raise ValueError('TCP data-offset byte not captured')
        tcp_header=(packet[offset+ihl+12]>>4)*4
        if tcp_header<20 or total<ihl+tcp_header:raise ValueError('Invalid TCP header length')
        payload=total-ihl-tcp_header
    return {'src_nf':reverse[src],'dst_nf':reverse[dst],'ip_bytes':total,'tcp_payload_bytes':payload}

def aggregate(pcap,mapping,start_ns,end_ns,out):
    if end_ns<=start_ns:raise ValueError('Empty capture analysis interval')
    out=Path(out);out.mkdir(parents=True,exist_ok=True)
    buckets={};raw=excluded=outside=unknown=0
    names=sorted(mapping)
    nf={n:{'nf':n,'tx_packets':0,'rx_packets':0,'tx_ip_bytes':0,'rx_ip_bytes':0,
           'tx_tcp_payload_bytes':0,'rx_tcp_payload_bytes':0,'tx_payload_unknown_packets':0,'rx_payload_unknown_packets':0} for n in names}
    totals={'packets':0,'ip_bytes':0,'tcp_payload_bytes':0,'tcp_payload_unknown_packets':0}
    for timestamp,packet,linktype,original in read_pcap(pcap):
        raw+=1
        if not start_ns<=timestamp<end_ns:outside+=1;continue
        item=decode_packet(packet,linktype,mapping)
        if item is None:excluded+=1;continue
        src,dst=item['src_nf'],item['dst_nf'];key=(timestamp//10**9,src,dst)
        b=buckets.setdefault(key,[0,0,0,0]);b[0]+=1;b[1]+=item['ip_bytes']
        totals['packets']+=1;totals['ip_bytes']+=item['ip_bytes']
        if item['tcp_payload_bytes'] is None:b[3]+=1;totals['tcp_payload_unknown_packets']+=1
        else:b[2]+=item['tcp_payload_bytes'];totals['tcp_payload_bytes']+=item['tcp_payload_bytes']
        for direction,name in [('tx',src),('rx',dst)]:
            nf[name][direction+'_packets']+=1;nf[name][direction+'_ip_bytes']+=item['ip_bytes']
            if item['tcp_payload_bytes'] is None:nf[name][direction+'_payload_unknown_packets']+=1
            else:nf[name][direction+'_tcp_payload_bytes']+=item['tcp_payload_bytes']
    columns=['utc_bin','src_nf','dst_nf','packets','ip_bytes','tcp_payload_bytes','retransmissions','tcp_payload_unknown_packets','bin_coverage_s']
    with (out/'sbi-bytes.csv').open('w') as f:
        w=csv.writer(f);w.writerow(columns)
        for sec in range(start_ns//10**9,(end_ns+10**9-1)//10**9):
            coverage=(min(end_ns,(sec+1)*10**9)-max(start_ns,sec*10**9))/10**9
            for src in names:
                for dst in names:
                    if src==dst:continue
                    packets,ip_bytes,payload,unknown=buckets.get((sec,src,dst),(0,0,0,0))
                    w.writerow([utc_ns(sec*10**9),src,dst,packets,ip_bytes,'' if unknown else payload,'',unknown,f'{coverage:.9f}'])
    for item in nf.values():
        for direction in ('tx','rx'):
            if item[direction+'_payload_unknown_packets']:item[direction+'_tcp_payload_bytes']=None
    if totals['tcp_payload_unknown_packets']:totals['tcp_payload_bytes']=None
    with (out/'sbi-nf-totals.csv').open('w') as f:
        w=csv.DictWriter(f,fieldnames=list(next(iter(nf.values()))));w.writeheader();w.writerows(nf.values())
    result={'interval_start_utc':utc_ns(start_ns),'interval_end_utc_exclusive':utc_ns(end_ns),
            'totals':totals,'nf_totals':list(nf.values()),'raw_pcap_records':raw,'records_outside_interval':outside,
            'excluded_records':excluded,'complete_zero_bins':True,'retransmissions':'not_computed',
            'fractional_window_note':'UTC bins crossing analysis boundaries are partial; exact new fractional windows require recutting the raw pcap.'}
    (out/'sbi-summary.json').write_text(json.dumps(result,indent=2)+'\n')
    return result

def parse_capture_stats(text):
    result={}
    for key,pattern in [('packets_captured',r'(\d+) packets? captured'),
                        ('packets_received_by_filter',r'(\d+) packets? received by filter'),
                        ('kernel_drops',r'(\d+) packets? dropped by kernel'),
                        ('interface_drops',r'(\d+) packets? dropped by interface')]:
        matches=re.findall(pattern,text);result[key]=int(matches[-1]) if matches else None
    if result['kernel_drops'] is None or result['packets_captured'] is None:raise ValueError('Missing final tcpdump capture statistics')
    return result

class Capture:
    def __init__(self,out,mapping,interface='br-ogs'):
        self.out,self.mapping,self.interface=Path(out),mapping,interface
        self.process=None;self.console=None
        self.info={'interface':interface,'direction':'incoming','snaplen':SNAPLEN,'nf_ip_map':mapping,
                   'bpf_filter':capture_filter(mapping),'capture_ready':False,
                   'counting':{'main':'IPv4 total length, including IP/TCP headers, ACKs, handshake traffic and retransmissions',
                    'tcp_payload':'IPv4 total length minus IP/TCP header lengths; retransmitted bytes included; not HTTP/2 bytes',
                    'global':'Sum each packet once at its source; per-NF TX and RX are views, never add both for network total',
                    'retransmissions':'Classification not computed; CSV field blank, not zero',
                    'fragments':'IP bytes retained; fragmented TCP payload is unknown, not zero',
                    'snaplen':'96-byte prefix may include encrypted payload prefix; lengths come from IP/TCP headers, not stored caplen',
                    'observation':'Single Linux bridge incoming observation; packet/header counts may reflect host segmentation/coalescing offloads',
                    'drop_counter':'capture_drops is tcpdump kernel_drops; absent interface counter is unknown, not inferred from received minus captured'},
                   'pcap_file':str(self.out/'sbi.pcap'),'bytes_file':str(self.out/'sbi-bytes.csv'),
                   'nf_totals_file':str(self.out/'sbi-nf-totals.csv'),'summary_file':str(self.out/'sbi-summary.json')}
        self._last_cpu=None

    def start(self):
        self.console=(self.out/'tcpdump.log').open('w')
        cmd=['/usr/bin/tcpdump','-i',self.interface,'-Q','in','-n','-s',str(SNAPLEN),'-B','4096',
             '--immediate-mode','-U','-Z','root','-w',str(self.out/'sbi.pcap'),self.info['bpf_filter']]
        self.process=subprocess.Popen(cmd,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,
                                      env={**os.environ,'LC_ALL':'C'}) # Same group as collector: gate cleanup owns both.
        os.set_blocking(self.process.stderr.fileno(),False)
        for _ in range(100):
            self.drain_stderr()
            text=(self.out/'tcpdump.log').read_text()
            if self.process.poll() is not None:raise RuntimeError('tcpdump startup failed: '+text)
            if 'listening on ' in text:
                self.info.update(capture_ready=True,ready_utc=utc_ns(time.time_ns()),pid=self.process.pid)
                return
            time.sleep(.05)
        self.stop()
        raise RuntimeError('tcpdump did not report readiness')

    def drain_stderr(self):
        # tcpdump's Ubuntu AppArmor profile can write an anonymous pipe; only
        # the collector writes our .log file. Never broaden the profile.
        if self.process is None or self.console is None:return
        while True:
            try:data=os.read(self.process.stderr.fileno(),65536)
            except BlockingIOError:break
            if not data:break
            self.console.write(data.decode(errors='replace'));self.console.flush()

    def usage(self):
        self.drain_stderr()
        if self.process.poll() is not None:raise RuntimeError('tcpdump exited during monitoring')
        fields=Path('/proc/'+str(self.process.pid)+'/stat').read_text().rsplit(')',1)[1].split()
        ticks=int(fields[11])+int(fields[12]);rss=int(fields[21])*os.sysconf('SC_PAGE_SIZE');now=time.monotonic()
        cpu=None
        if self._last_cpu:
            before,then=self._last_cpu;cpu=100*(ticks-before)/os.sysconf('SC_CLK_TCK')/(now-then)
        self._last_cpu=(ticks,now)
        return cpu,rss

    def stop(self):
        if self.process is None:return
        if self.process.poll() is not None:raise RuntimeError('tcpdump stopped before collector requested the capture end')
        self.info['stop_requested_utc']=utc_ns(time.time_ns())
        self.process.send_signal(signal.SIGINT)
        try:self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill();self.process.wait();raise RuntimeError('tcpdump required forced termination')
        self.info['stopped_utc']=utc_ns(time.time_ns())
        self.drain_stderr()
        self.process.stderr.close()
        if self.console:self.console.close();self.console=None
        if self.process.returncode!=0:raise RuntimeError('tcpdump failed, exit='+str(self.process.returncode))
        self.info['statistics']=parse_capture_stats((self.out/'tcpdump.log').read_text())
        self.info['capture_ready']=False
        return self.info

if __name__=='__main__':
    parser=argparse.ArgumentParser(description='Re-cut raw SBI pcap to an exact UTC interval, including fractional boundaries.')
    parser.add_argument('--pcap',type=Path,required=True);parser.add_argument('--metadata',type=Path,required=True)
    parser.add_argument('--start',required=True);parser.add_argument('--end',required=True);parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();metadata=json.loads(args.metadata.read_text())
    result=aggregate(args.pcap,metadata['nf_ip_map'],time_ns(args.start),time_ns(args.end),args.output)
    print(json.dumps(result['totals']))
