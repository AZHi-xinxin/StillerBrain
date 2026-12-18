"""Assemble the packaged desktop scene with its in-process ST adapter."""
from pathlib import Path
HERE = Path(__file__).resolve().parent
UI = HERE / 'ui'

def page(paper=False):
    read = lambda name: (UI / name).read_text(encoding='utf-8')
    source = read('scene.html')
    def replace(before, after):
        nonlocal source
        if source.count(before)!=1:
            raise RuntimeError("星海页面版本与宿主不匹配")
        source=source.replace(before, after)
    replace('</style>',read('online.css')+'</style>')
    primary=next(line for line in source.splitlines() if 'id="dkexplore"' in line)
    preview=next(line for line in source.splitlines() if 'id="dkwall"' in line)
    replace(preview+chr(10)+primary,primary.replace('dkalt','dkmain')+chr(10)+preview.replace('dkmain','dkalt'))
    replace('壁纸取景','星海视角')
    replace('<div class="dklabel">星海视角',read('online.html')+'<div class="dklabel">星海视角')
    replace('<div id="walltools"',read('dialog.html')+'<div id="walltools"')
    replace("$('#dksource').textContent=(atlas?'本地快照':'示例星图')+' · '+withCommas(amount);",'renderLink();')
    replace('function reflectAmount(){','function reflectAmount(){\n renderLink();')
    replace('boot().then(openDesktop).catch(onFailure);',read('sync.js')+'\n'+read('online.js')+'\nboot().then(openDesktop).then(bindUI).catch(onFailure);')
    replace("boot().then(openDesktop).then(bindUI).catch(onFailure);",
            read('cruise.js')+"\nboot().then(openDesktop).then(bindUI).catch(onFailure);")
    if paper:
        replace('<html lang="zh-CN">','<html lang="zh-CN" data-wall="1">')
        replace('boot().then(openDesktop).then(bindUI).catch(onFailure);',read('wall-render.js')+
                "\nboot().then(openDesktop).then(wallBoot).catch(()=>window.webkit.messageHandlers.wall.postMessage('failed'));")
        replace("const reduced=matchMedia('(prefers-reduced-motion: reduce)').matches;","const reduced=false;")
        replace('</style>', 'body{background:#040609}#ui,#desk,#tip,#reveal,#load,#walltools,#walltip{display:none!important}</style>')
    else:
        replace('</style>',read('wall.css')+'</style>')
        preview=next(line for line in source.splitlines() if 'id="dkwall"' in line)
        replace(preview,'<div class="wpRow"><button id="wpOpen">设置桌面壁纸</button>'+
                preview.replace('预览动态壁纸','预览')+'</div>')
        replace('<div id="walltools"',read('wall.html')+'<div id="walltools"')
        replace('boot().then(openDesktop).then(bindUI).catch(onFailure);',read('wall.js')+
                '\nboot().then(openDesktop).then(bindUI).then(setupPaper).catch(onFailure);')
        replace('function renderLink(){','function renderLink(){\n updatePaper();')
        replace('deskLens=id;', 'deskLens=id;updatePaper();')
        replace('quality=q;frameSamples=', 'quality=q;updatePaper();frameSamples=')
        replace('colorMix=Number(slider.value)/55;', 'updatePaper();colorMix=Number(slider.value)/55;')
        replace('if(!waiting&&!document.hidden&&!linkDialog.open', 'if(!waiting&&(!document.hidden||wallState?.active)&&!linkDialog.open')
    replace('<title>', '<script>'+read('windows.js')+'</script><title>')
    return source

if __name__=='__main__': print('assembled',len(page()))
