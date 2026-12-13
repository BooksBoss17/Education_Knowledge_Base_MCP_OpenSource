
const {scene,camera,paint,canvas,sun,rim}=stage(5.9,"radial-gradient(ellipse at 63% 26%, #214d9c, #102450 59%, #071636)",[0,0,10]);
sun.position.set(-4,5,3);sun.intensity=3.6;rim.intensity=4.8;scene.children[0].intensity=.77;
const stars=new THREE.BufferGeometry(),coords=[];
for(let i=0;i<310;i++)coords.push((i*786.4%1531)/90-8,(i*i*21.7%617)/96-3.2,-5-i%3);
stars.setAttribute('position',new THREE.Float32BufferAttribute(coords,3));
scene.add(new THREE.Points(stars,new THREE.PointsMaterial({size:.023,color:0xc4deff,opacity:.8,transparent:true})));
const globe=group(scene,-.11,-.04);globe.rotation.order="ZXY";
const image=document.createElement('canvas');image.width=1024;image.height=512;
const cx=image.getContext('2d');
const grad=cx.createLinearGradient(0,0,0,512);
for(const [a,b] of [[0,'#a8e1fb'],[.18,'#69b9f4'],[.31,'#3678da'],[.42,'#4c98ee'],[.47,'#89d2ff'],[.59,'#3271cf'],[.7,'#1252aa'],[.88,'#2542a9'],[1,'#4599ef']])grad.addColorStop(a,b);
cx.fillStyle=grad;cx.fillRect(0,0,1024,512);
for(let i=0;i<105;i++){
 const y=i*91%512;
 cx.strokeStyle=i%4===0?"#052b8e25":"#dcf4ff29";cx.beginPath();
 cx.lineWidth=.6+i%7;
 for(let x=0;x<=1024;x+=4)cx.lineTo(x,y+7*Math.sin(Math.PI*x/256+y*.014)+2*Math.cos(x*Math.PI/64+y*.028));
 cx.stroke();
}
const texture=new THREE.CanvasTexture(image);texture.colorSpace=THREE.SRGBColorSpace;
const planet=mesh(globe,new THREE.SphereGeometry(1.84,72,48),0xffffff,0,0,0,{map:texture,roughness:.9});
const disc=group(globe);disc.rotation.x=-Math.PI/2+.07;
for(const [r,s,c,op] of [[2.31,2.4,0xffd789,.56],[2.43,2.64,0xffe0ad,.9],[2.66,2.92,0xffb555,1],[2.94,3.02,0xffd2a5,.9],[3.08,3.39,0xffe9b6,.87],[3.43,3.47,0x9fdaf8,.9],[3.52,3.59,0xf9e1c4,.55]]){
 const band=mesh(disc,new THREE.RingGeometry(r,s,160),c,0,0,0,{side:THREE.DoubleSide,transparent:true,opacity:op,emissive:c,emissiveIntensity:.29});band.renderOrder=2;
}
const moon=mesh(scene,new THREE.SphereGeometry(.245,26,18),0xffbe74);
const blue=mesh(scene,new THREE.SphereGeometry(.15,26,18),0x80e6f1,3.58,-.91,0);
let x=0,z=.32;
pointer(canvas,(a,b)=>{x=Math.max(-.66,Math.min(.56,x+b*2));z+=a*2.35;root.dataset.moved='yes'});
tick(t=>{
 if(reduce)t=0;
 moon.position.set(-3.94*Math.cos(t*.31),1.14*Math.cos(t*.31)+.46*Math.sin(t*.31),3.58*Math.sin(t*.31));
 planet.rotation.y=t*.14;globe.rotation.z=z+.043*Math.sin(t*.4);globe.rotation.x=.18+x+.06*Math.cos(t*.5);
 const extent=Math.hypot(Math.sin(globe.rotation.z),Math.cos(globe.rotation.z)*Math.sin(globe.rotation.x+.07));
 camera.zoom=Math.min(1,.743/extent);
 camera.updateProjectionMatrix();
 paint();
});ready();
