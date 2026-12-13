
const {scene,camera,paint,canvas}=stage(7.2,"linear-gradient(#9cd6f7,#e0f7ff 62%,#c5e9f5)",[4.5,3.65,10]);
const controls=new THREE.OrbitControls(camera,canvas);
controls.enablePan=false;controls.enableZoom=false;controls.minPolarAngle=.34;controls.maxPolarAngle=1.52;
controls.autoRotate=!reduce&&!still;controls.autoRotateSpeed=.66;controls.rotateSpeed=.56;
controls.addEventListener("start",()=>{controls.autoRotate=false;root.dataset.moved='yes'});
canvas.ondblclick=()=>{controls.reset();controls.autoRotate=!reduce};
canvas.style.cursor="grab";
const box=(g,c,x,y,z,w,h,d)=>mesh(g,new THREE.BoxGeometry(w,h,d),c,x,y,z);
const cone=(g,c,x,y,z,u,v,h,n=12)=>mesh(g,new THREE.CylinderGeometry(u,v,h,n),c,x,y,z,{flatShading:true});
const group0=group(scene,0,-.88,0);
const ground=cone(group0,0x62ae60,0,-.12,0,3.38,3.37,.31,20);
ground.scale.z=.74;
const base=cone(group0,0xb77347,0,-.62,0,3.34,2.84,.78,20);base.scale.z=.74;
const skirt=cone(group0,0x8d5a45,0,-1.18,0,2.85,1.63,.41,20);skirt.scale.z=.74;
const mill=group(group0,-.4,0,0),red=0xcb4e2f,cream=0xffebbb,ink=0x35516b;
cone(mill,cream,0,.99,0,.53,.77,2);
cone(mill,red,0,2.29,0,.05,.8,.74);
cone(mill,0x874432,0,1.96,0,.78,.78,.11);
cone(mill,0xb37950,0,.1,0,.84,.84,.21);
box(mill,ink,0,.46,.701,.35,.71,.11);
box(mill,ink,.632,1.06,.08,.12,.30,.22);
const hub=group(mill,0,1.93,.84);
for(let i=0;i<4;i++){
 const leaf=group(hub);leaf.rotation.z=i*Math.PI/2;
 box(leaf,0x713c25,0,.77,0,.075,1.54,.08);
 box(leaf,0xfff6d5,.17,.99,0,.29,1.08,.052);
 for(let j=0;j<4;j++)box(leaf,0xb07841,.163,.57+j*.255,.055,.315,.035,.034);
}
mesh(hub,new THREE.SphereGeometry(.155,24,14),0xe29140);
for(const [x,y,s] of [[-2.17,.16,.96],[-1.79,-.94,.72],[1.16,-1.31,.85],[2.1,-.49,1.02],[2.58,.45,.72],[1.87,1.28,.85],[-2.4,1.04,.68]]){
 const tree=group(group0,x,0,y);tree.scale.setScalar(s);
 cone(tree,0x875434,0,.35,0,.081,.12,.7);
 for(let j=0;j<3;j++)cone(tree,[0x127762,0x209073,0x45ad77][j],0,.76+j*.39,0,.018,.52-.09*j,1.04,7);
}
const cottage=group(group0,1.06,0,.46);cottage.rotation.y=-.24;
box(cottage,0xffca75,0,.4,0,1,.8,.88);
for(let j of [-1,1]){
 const roof=box(cottage,0xcb5039,.293*j,.87,0,.8,.108,1.11);roof.rotation.z=-.704*j;
}
box(cottage,ink,0,.39,.453,.23,.52,.05);
box(cottage,0xe9d5af,.25,1.045,-.26,.16,.5,.185);
for(let j=0;j<6;j++)box(group0,0xead8af,-.4+.088*j,.049,.89+j*.28,.49,.04,.214);
for(let j=0;j<65;j++){
 const x=(j*77%113)/18-3,y=(j*93%117)/24-2.3;
 if(x*x/9+y*y/4.9<1&&y>.44&&Math.abs(x)>.55)mesh(group0,new THREE.IcosahedronGeometry(.069+j%3*.017),[0xffcf22,0xff7556,0xfff1ca][j%3],x,.123,y);
}
softCloud(scene,-4.52,1.38,-1.2,1.14);softCloud(scene,3.4,1.66,-1,.92);
tick((t,dt)=>{
 hub.rotation.z=.52+(reduce?0:t*.69);
 if(!still)controls.update(dt);paint();
});ready();
