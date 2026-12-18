// This view has a single-purpose channel. ST stays in the main window.
function wallBoot(){
 const bridge=window.webkit.messageHandlers.wall;
 let lens=null, signature='',shown=false;
 window.paperFrame=data=>{
   try{
     const next=JSON.stringify([data.stars,data.trails,data.demo]);
     const reset=next!==signature||lens!==data.lens;
     if(next!==signature){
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
       signature=next
     }
     if(reset){lens=data.lens;setScene(lens)}
     cruise.configure(data.cruise,q=>bridge.postMessage('line:'+JSON.stringify(q)),reset);
     if(data.quality!==quality)pickQuality(data.quality);
     colorMix=data.color;shine=data.light;
     invalidate();
     if(!shown){shown=true;draw(1);bridge.postMessage('shown')}
   }catch{bridge.postMessage('failed')}
 };
 bridge.postMessage('ready')
}
