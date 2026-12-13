"use strict";
const root=document.body;
const still=!!window.studioParams?.poster;
const reduce=matchMedia("(prefers-reduced-motion:reduce)").matches;
function unavailable(error){
  root.dataset.failed="true";
  parent.postMessage({type:"keye-preview-unavailable"},"*");
}
function ready(){root.dataset.ready="true"}
function size(fn){fn(innerWidth,innerHeight);addEventListener("resize",()=>fn(innerWidth,innerHeight))}
function tick(fn,fps=30){
  let last,clock=0;
  const draw=now=>{
    const dt=last==null?0:Math.min((now-last)/1000,.067);
    if(!document.hidden&&(last==null||dt>=1/fps-.001)){
      last=now;clock+=dt;fn(clock,dt);
    }
    requestAnimationFrame(draw);
  };
  if(!still)requestAnimationFrame(draw);
  fn(0,0);
}
function pointer(el,move){
  el.style.cursor="grab";let prev=null;
  el.onpointerdown=e=>{
    if(e.button!==0)return;
    prev=[e.clientX,e.clientY];el.setPointerCapture(e.pointerId);el.style.cursor="grabbing";
  };
  el.onpointermove=e=>{
    if(!prev||!el.hasPointerCapture(e.pointerId))return;
    move((e.clientX-prev[0])/el.clientWidth,(e.clientY-prev[1])/el.clientHeight);
    prev=[e.clientX,e.clientY];
  };
  el.onpointerup=el.onlostpointercapture=el.onpointercancel=()=>{prev=null;el.style.cursor="grab"};
}
function stage(height,background,eye=[4,3,7]){
  root.style.background=background;
  const canvas=document.createElement("canvas");root.append(canvas);
  const context=canvas.getContext('webgl2',{alpha:true,antialias:true});
  if(!context)throw Error("WebGL2 unavailable");
  const renderer=new THREE.WebGLRenderer({canvas,context,alpha:true,antialias:true});
  renderer.setPixelRatio(Math.min(2,devicePixelRatio||1));
  renderer.setClearColor(0,0);
  const scene=new THREE.Scene(),camera=new THREE.OrthographicCamera(-1,1,1,-1,.1,150);
  camera.position.set(...eye);camera.lookAt(0,0,0);
  scene.add(new THREE.HemisphereLight(0xfffaff,0xa7b5cd,1.97));
  const sun=new THREE.DirectionalLight(0xffefd5,2.54);
  sun.position.set(-3,6,5);scene.add(sun);
  const rim=new THREE.DirectionalLight(0xc0e9ff,2.28);rim.position.set(4,4,-6);scene.add(rim);
  const paint=()=>renderer.render(scene,camera);
  size((w,h)=>{
    if(!w||!h)return;
    const half=height/2*Math.max(1,1.68*h/w);
    camera.left=-half*w/h;camera.right=half*w/h;camera.top=half;camera.bottom=-half;
    camera.updateProjectionMatrix();renderer.setSize(w,h);paint();
  });
  return {scene,camera,renderer,paint,canvas,sun,rim};
}
function mesh(parent,shape,color,x=0,y=0,z=0,opts={}){
  const obj=new THREE.Mesh(shape,new THREE.MeshStandardMaterial({color,roughness:.78,...opts}));
  obj.position.set(x,y,z);parent.add(obj);return obj;
}
function group(parent,x=0,y=0,z=0){
 const g=new THREE.Group();g.position.set(x,y,z);parent.add(g);return g;
}
function softCloud(parent,x,y,z,s=1){
  const c=group(parent,x,y,z);c.scale.setScalar(s);
  for(const [u,v,r] of [[-.42,-.04,.34],[0,.12,.48],[.46,0,.32],[.07,-.045,.42]]){
    const part=mesh(c,new THREE.IcosahedronGeometry(r,1),0xffffff,u,v,0,{flatShading:true});
    part.scale.set(1.18,.77,1);
  }
  return c;
}
