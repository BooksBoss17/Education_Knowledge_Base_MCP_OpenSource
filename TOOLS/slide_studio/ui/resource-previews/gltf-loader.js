
const {scene,canvas,paint}=stage(4.84,"radial-gradient(ellipse at 40% 74%,#fff3db,#ffbf8e 68%,#ff9277)",[-5,2.57,9]);
const bytes=Uint8Array.from(atob("__PLANE__"),v=>v.charCodeAt(0));
const clouds=[softCloud(scene,-3.98,1.03,-.13,.86),softCloud(scene,1.8,.98,-2.41,1.08),softCloud(scene,2.57,-.97,2.2,1.01)];
new THREE.GLTFLoader().parse(bytes.buffer,"",model=>{
  const plane=model.scene,prop=plane.getObjectByName("Propeller");scene.add(plane);
  canvas.style.cursor="pointer";
  let heading=0;
  canvas.onclick=()=>{heading+=Math.PI;root.dataset.moved="yes"};
  tick((t,dt)=>{
    if(reduce)t=0;
    const old=plane.rotation.y;
    plane.rotation.y+=(heading-plane.rotation.y)*(reduce?1:1-Math.exp(-2.66*dt));
    plane.rotation.z=-.08+.036*Math.sin(t*1.35);
    plane.rotation.x=.097*Math.cos(t*1.1)-Math.min(.48,Math.abs(heading-old)*.36);
    plane.position.y=.14*Math.sin(t*1.66);
    if(prop)prop.rotation.x=t*13.32+.52;
    clouds.forEach((c,j)=>{c.position.x+=dt*.43;if(c.position.x>7.85)c.position.x=-7.9});
    paint();
  });
  ready();
},unavailable);
