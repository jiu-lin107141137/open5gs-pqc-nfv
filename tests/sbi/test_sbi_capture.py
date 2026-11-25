import csv
import importlib.util
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest

P=Path(__file__).resolve().parents[2]/'scripts/sbi_capture.py'
spec=importlib.util.spec_from_file_location('sbi',P)
sbi=importlib.util.module_from_spec(spec)
if P.exists():spec.loader.exec_module(sbi)
MAPPING={'amf':'10.33.33.4','nrf':'10.33.33.3'}

def packet(src='10.33.33.4',dst='10.33.33.3',total=1400,flags=0,proto=6):
    import socket
    ip=struct.pack('!BBHHHBBH4s4s',0x45,0,total,123,flags,64,proto,0,socket.inet_aton(src),socket.inet_aton(dst))
    tcp=struct.pack('!HHIIBBHHH',12345,443,100,0,0x50,0x10,65535,0,0)
    return (b'\x00'*12+b'\x08\x00'+ip+tcp+b'x'*max(0,total-40))[:96]

def pcap(records,linktype=1,endian='<',nano=False):
    magic=(0xa1b23c4d if nano else 0xa1b2c3d4)
    data=struct.pack(endian+'IHHIIII',magic,2,4,0,0,96,linktype)
    for ns,p,orig in records:
        sec,frac=divmod(ns,10**9)
        data+=struct.pack(endian+'IIII',sec,frac if nano else frac//1000,len(p),orig)+p
    return data

class PacketAccounting(unittest.TestCase):
    def test_truncated_capture_counts_original_ip_length(self):
        r=sbi.decode_packet(packet(),1,MAPPING)
        self.assertEqual(r['ip_bytes'],1400)
        self.assertEqual(r['tcp_payload_bytes'],1360)
        self.assertEqual(r['src_nf'],'amf');self.assertEqual(r['dst_nf'],'nrf')

    def test_ack_counts_headers_and_excludes_other_containers(self):
        self.assertEqual(sbi.decode_packet(packet(total=40),1,MAPPING)['tcp_payload_bytes'],0)
        self.assertIsNone(sbi.decode_packet(packet(src='10.33.33.99'),1,MAPPING))
        self.assertIsNone(sbi.decode_packet(packet(proto=17),1,MAPPING))
        self.assertIsNone(sbi.decode_packet(packet(dst=MAPPING['amf']),1,MAPPING))

    def test_fragment_payload_unknown_not_zero(self):
        r=sbi.decode_packet(packet(flags=0x2000),1,MAPPING)
        self.assertEqual(r['ip_bytes'],1400);self.assertIsNone(r['tcp_payload_bytes'])

    def test_full_bins_zero_rows_and_retransmissions_retained(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);raw=p/'test.pcap'
            raw.write_bytes(pcap([(1_500_000_000,packet(),1414),(1_600_000_000,packet(),1414),
                                  (2_000_000_000,packet(total=40),54),(3_000_000_000,packet(),1414)]))
            r=sbi.aggregate(raw,MAPPING,1_500_000_000,3_000_000_000,p)
            self.assertEqual(r['totals']['packets'],3)
            self.assertEqual(r['totals']['ip_bytes'],2840)
            self.assertEqual(r['totals']['tcp_payload_bytes'],2720)
            with (p/'sbi-bytes.csv').open() as f:rows=list(csv.DictReader(f))
            self.assertEqual(len(rows),4) # two seconds * two directed pairs, including idle reverse direction
            a=[x for x in rows if x['src_nf']=='amf']
            self.assertEqual([int(x['ip_bytes']) for x in a],[2800,40])
            self.assertEqual(float(a[0]['bin_coverage_s']),.5)
            self.assertEqual(sum(x['tx_ip_bytes'] for x in r['nf_totals']),2840)
            self.assertEqual(sum(x['rx_ip_bytes'] for x in r['nf_totals']),2840)

    def test_big_endian_nano_and_corrupt_record(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'x.pcap'
            p.write_bytes(pcap([(1234567890,packet(),1414)],endian='>',nano=True))
            rows=list(sbi.read_pcap(p));self.assertEqual(rows[0][0],1234567890)
            p.write_bytes(p.read_bytes()[:-1])
            with self.assertRaises(ValueError):list(sbi.read_pcap(p))

class CaptureStats(unittest.TestCase):
    def test_kernel_drop_counter_not_received_minus_captured(self):
        r=sbi.parse_capture_stats('12 packets captured\n28 packets received by filter\n3 packets dropped by kernel\n')
        self.assertEqual(r['kernel_drops'],3)
        self.assertIsNone(r['interface_drops'])
        with self.assertRaises(ValueError):sbi.parse_capture_stats('listening on br-ogs')

if __name__=='__main__':unittest.main()
