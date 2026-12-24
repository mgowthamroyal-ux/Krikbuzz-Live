"""Pack the static version as a single local HTML file with original PNG bytes."""
from pathlib import Path
import base64, json

base=Path(__file__).resolve().parent
dist=base/'dist'
assets=dist/'assets'
def uri(filename,kind):
    return 'data:'+kind+';base64,'+base64.b64encode((assets/filename).read_bytes()).decode()
html=(dist/'index.html').read_text()
html=html.replace('<link rel="preload" as="font" type="font/ttf" href="assets/display.ttf" crossorigin>', '')
html=html.replace('<link rel="manifest" href="manifest.webmanifest">', '')
html=html.replace('<link rel="apple-touch-icon" href="assets/icon-192.png">', '')
html=html.replace("assets/k.svg",uri("k.svg","image/svg+xml"))
css=(dist/"style.css").read_text()
variables=[]
for filename in ("desktop","mobile"):
    variables.append('--'+filename+':url('+uri(filename+'.png','image/png')+')')
    css=css.replace('url(assets/'+filename+'.png)','var(--'+filename+')')
for filename in ("display","bold","regular"):
    css=css.replace('url(assets/'+filename+'.ttf)','url('+uri(filename+'.ttf','font/ttf')+')')
css=':root{'+ ';'.join(variables)+'}\n'+css
html=html.replace('<link rel="stylesheet" href="style.css">','<style>'+css+'</style>')
js=(dist/'app.js').read_text().replace('assets/icons.svg#','#')
js=js.replace("const response=await fetch('match.json');fixture=(await response.json()).map", "fixture="+json.dumps(json.loads((dist/'match.json').read_text()))+".map")
assert "fetch('match.json')" not in js
html=html.replace('<script defer src="app.js"></script>','')
symbols=(assets/'icons.svg').read_text().replace('<svg ', '<svg style="position:absolute;width:0;height:0" aria-hidden="true" ')
html=html.replace('</body>',symbols+'<script>'+js+'</script></body>')
assert 'assets/' not in html and '<script>' in html
(base/'Open-Krikbuzz.html').write_text(html,encoding='utf-8')
