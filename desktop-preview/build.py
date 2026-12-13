"""Build the offline Windows x64 demo with the installed .NET Framework compiler."""
import hashlib
import os
import sys
from pathlib import Path
import subprocess
import tempfile
from urllib.request import urlretrieve
import zipfile

root = Path(__file__).resolve().parent
live = '--live' in sys.argv
out = root / ('live' if live else 'bin')
out.mkdir(exist_ok=True)
version = '1.0.4370.26'
archive = Path(tempfile.gettempdir()) / f'h3-webview2-{version}.zip'
if not archive.exists():
    urlretrieve(f'https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/{version}/microsoft.web.webview2.{version}.nupkg', archive)
with archive.open('rb') as f:
    if hashlib.sha256(f.read()).hexdigest() != '1c0dacac84b70109b3fd42f90c53a0ba942abc3a87590d7a4e0ccd86e4a06cf4':
        raise ValueError('Unexpected WebView2 SDK hash')
    with zipfile.ZipFile(f) as pkg:
        for name in ['lib/net462/Microsoft.Web.WebView2.Core.dll',
                     'lib/net462/Microsoft.Web.WebView2.WinForms.dll',
                     'runtimes/win-x64/native/WebView2Loader.dll','LICENSE.txt','NOTICE.txt']:
            (out / Path(name).name).write_bytes(pkg.read(name))
compiler = Path(os.environ['WINDIR']) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
subprocess.run([compiler,'/nologo','/codepage:65001','/target:winexe','/platform:x64',
                *(['/define:LIVE','/out:Town.exe'] if live else ['/out:TownPreview.exe']),'/reference:Microsoft.Web.WebView2.Core.dll',
                '/reference:Microsoft.Web.WebView2.WinForms.dll',root/'Town.cs'],cwd=out,check=True)
