#!/usr/bin/env python3
"""Bounded native X11 closed-window recovery; URLs remain in private host state."""
import json
import sys
from consolidate_four import ct,ssh,STATE,run

XRESTORE='''import ctypes as C,ctypes.util,sys,time
x=C.CDLL(ctypes.util.find_library('X11'));t=C.CDLL(ctypes.util.find_library('Xtst'))
x.XOpenDisplay.restype=C.c_void_p;x.XOpenDisplay.argtypes=[C.c_char_p];d=x.XOpenDisplay(b':90');assert d
x.XDefaultRootWindow.argtypes=[C.c_void_p];x.XDefaultRootWindow.restype=C.c_ulong
x.XQueryTree.argtypes=[C.c_void_p,C.c_ulong,C.POINTER(C.c_ulong),C.POINTER(C.c_ulong),C.POINTER(C.POINTER(C.c_ulong)),C.POINTER(C.c_uint)]
class Hint(C.Structure): _fields_=[('name',C.c_char_p),('klass',C.c_char_p)]
x.XGetClassHint.argtypes=[C.c_void_p,C.c_ulong,C.POINTER(Hint)]
x.XGetGeometry.argtypes=[C.c_void_p,C.c_ulong,C.POINTER(C.c_ulong),C.POINTER(C.c_int),C.POINTER(C.c_int),C.POINTER(C.c_uint),C.POINTER(C.c_uint),C.POINTER(C.c_uint),C.POINTER(C.c_uint)]
r=C.c_ulong();p=C.c_ulong();children=C.POINTER(C.c_ulong)();n=C.c_uint();x.XQueryTree(d,x.XDefaultRootWindow(d),C.byref(r),C.byref(p),C.byref(children),C.byref(n))
windows=[]
for i in range(n.value):
 h=Hint()
 if x.XGetClassHint(d,children[i],C.byref(h)) and h.klass==('ChatGPT-'+sys.argv[1]).encode():
  px=C.c_int();py=C.c_int();w=C.c_uint();hh=C.c_uint();b=C.c_uint();dep=C.c_uint()
  x.XGetGeometry(d,children[i],C.byref(r),C.byref(px),C.byref(py),C.byref(w),C.byref(hh),C.byref(b),C.byref(dep));windows.append((w.value*hh.value,children[i]))
assert windows
win=max(windows)[1]
x.XSetInputFocus.argtypes=[C.c_void_p,C.c_ulong,C.c_int,C.c_ulong];x.XSetInputFocus(d,win,2,0)
x.XRaiseWindow.argtypes=[C.c_void_p,C.c_ulong];x.XRaiseWindow(d,win)
x.XKeysymToKeycode.argtypes=[C.c_void_p,C.c_ulong];x.XKeysymToKeycode.restype=C.c_uint
t.XTestFakeKeyEvent.argtypes=[C.c_void_p,C.c_uint,C.c_int,C.c_ulong]
keys=[x.XKeysymToKeycode(d,k) for k in [0xffe3,0xffe1,0x74]]
for k in keys:t.XTestFakeKeyEvent(d,k,1,0)
for k in reversed(keys):t.XTestFakeKeyEvent(d,k,0,0)
x.XFlush.argtypes=[C.c_void_p];x.XFlush(d)
time.sleep(5)
'''


def pages(i):
    code='import urllib.request,json;d=json.load(urllib.request.urlopen("http://127.0.0.1:'+str(9230+i)+'/json/list"));print(json.dumps([x for x in d if x.get("type")=="page"]))'
    return json.loads(ct(307,['python3','-c',code]).stdout)


def save(i,label,payload):
    ssh('proxmox',['python3','-c','from pathlib import Path\nimport sys\np=Path(sys.argv[1]);p.write_bytes(sys.stdin.buffer.read());p.chmod(0o600)',STATE+f'/desk-recovery-pro-{i}-{label}.json'],input=json.dumps(payload).encode())


def restore(i):
    d=json.loads(run(['/home/lagyeongjun/CD/chatgpt-api/chatgpt-api','generation',f'pro-{i}','--json'],timeout=50).stdout)
    assert d['state']=='IDLE' and d['scan_complete'] and not d['ui_busy']
    before=pages(i);save(i,'before',before)
    ct(307,['runuser','-u','lagyeongjun','--','env','DISPLAY=:90','XAUTHORITY=/run/chatgpt-web-display/Xauthority','python3','-c',XRESTORE,f'pro-{i}'],timeout=20)
    after=pages(i);save(i,'after',after)
    new=[p for p in after if p['id'] not in {x['id'] for x in before}]
    print('restored_window',i,'before',len(before),'after',len(after),'added',len(new),flush=True)


if __name__=='__main__':
    restore(int(sys.argv[1]))
