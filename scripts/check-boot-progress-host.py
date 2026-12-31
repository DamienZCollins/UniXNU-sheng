#!/usr/bin/env python3
"""ASAN/UBSAN checks of the production bounded recorder and pixel writer."""
import hashlib
import json
from pathlib import Path
import subprocess

root=Path(__file__).resolve().parents[1]
out=root/'build/ufs-root-diagnostics/progress/host'
out.mkdir(parents=True,exist_ok=True)
(out/'report.json').unlink(missing_ok=True)
package=root/'kits/sheng' if (root/'kits/sheng').is_dir() else root/'package'
source=package/'BootProgressTests.c'
uefi=root/'uefi-sheng' if (root/'uefi-sheng').is_dir() else root.parent/'uefi-sheng'
font=uefi/'Silicon/Silicium/SiliciumPkg/Library/FrameBufferSerialPortLib/Font.h'
if not font.is_file():
    raise SystemExit('Missing the pinned uefi-sheng FrameBufferSerialPortLib font')
subprocess.run(['clang','-std=c11','-O1','-g','-Wall','-Wextra','-Werror','-fsanitize=address,undefined',
  '-I'+str(font.parent),
  str(source),'-o',str(out/'test')],check=True,timeout=60)
r=subprocess.run([str(out/'test')],check=True,capture_output=True,text=True,timeout=30)
(out/'report.json').write_text(json.dumps({'passed':True,'output':r.stdout,
  'sources':{str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest() for p in
   [source,source.with_name('BootProgressCore.h'),source.with_name('BootProgressDisplay.h')]},
  'font_sha256':hashlib.sha256(font.read_bytes()).hexdigest(),
  'hardware_observed':False},indent=2)+'\n')
print(r.stdout,end='')
