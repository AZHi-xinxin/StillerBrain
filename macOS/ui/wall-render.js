// This view has a single-purpose channel. ST stays in the main window.
function wallBoot(){
 const bridge=window.webkit.messageHandlers.wall;
 let lens=null, signature='',shown=false;
 window.paperFrame=data=>{
   try{
     const next=JSON.stringify([data.stars,data.trails,data.demo]);
     if(next!==signature){
       const pose=cam;
       if(data.stars){
         const map=readMap({
           nodes:data.stars.map(([k,t])=>({k:brainKeys[k],t})),links:[],
           transient:data.trails.map(([t,expires])=>({t,expires,line:'·'}))
         });
         for(const s of map)s.slot=data.stars[s.ix][2];
         showMap(map);
         desktopUpload()
       }else{
         demoCount=data.demo;
         showMap(null)
       }
       if(lens!==null){cam=pose;mode=lens}
       signature=next
     }
     if(lens!==data.lens){lens=data.lens;setScene(lens)}
     if(data.quality!==quality)pickQuality(data.quality);
     colorMix=data.color;shine=data.light;
     invalidate();
     if(!shown){shown=true;draw(1);bridge.postMessage('shown')}
   }catch{bridge.postMessage('failed')}
 };
 bridge.postMessage('ready')
}
