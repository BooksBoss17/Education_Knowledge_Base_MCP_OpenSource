const canvas=document.createElement("canvas");
root.append(canvas);
root.style.background="linear-gradient(150deg,#ecffef,#a7e4df)";
canvas.style.cssText="width:100vw;height:100vh;cursor:crosshair";
const ctx=canvas.getContext("2d");
const W=640,H=still?246:350;
const {Engine,Bodies,Composite,Body}=Matter;
const world=Engine.create({enableSleeping:true});
world.gravity.y=.91;
const colors=[["#ffc95b","#f49714"],["#ff9582","#ef4d54"],["#63b0ff","#195ede"],["#5ee4c4","#00908c"],["#bb9fff","#7144d5"]];
const balls=[],bars=[];
function block(x,y,w,h,angle=0,show=false){
 const bar=Bodies.rectangle(x,y,w,h,{angle,isStatic:true,restitution:.42,chamfer:{radius:5}});
 Composite.add(world.world,bar);
 if(show)bars.push({x,y,w,h,angle});
}
block(-20,H/2,40,H*2);block(W+20,H/2,40,H*2);block(W/2,H+18,W+80,36);
block(133,H*.54,164,16,.28,true);
block(501,H*.44,177,16,-.34,true);
block(346,H*.8,138,16,.28,true);
function ball(x,y,r,i){
 if(balls.length>=36)Composite.remove(world.world,balls.shift());
 const b=Bodies.circle(x,y,r,{restitution:.81,friction:.09,frictionAir:.004});
 b.paint=colors[i%colors.length];balls.push(b);Composite.add(world.world,b);
 return b;
}
[[109,.25,34,0],[192,.42,24,1],[268,.18,18,3],[291,.49,37,2],[368,.34,21,0],
 [464,.29,32,4],[535,.17,20,2],[505,.77,27,1],[58,.75,20,2],[589,.55,21,0],
 [205,.82,19,4],[406,.65,15,3],[142,.77,12,3]].forEach(([x,y,r,i])=>ball(x,y*H,r,i));
let k=0,s=1,ox=0,oy=0;
size((w,h)=>{
 const dpr=Math.min(2,devicePixelRatio||1);
 canvas.width=w*dpr;canvas.height=h*dpr;
 s=Math.min(w/W,h/H);ox=(w-W*s)/2;oy=(h-H*s)/2;
 ctx.setTransform(dpr*s,0,0,dpr*s,dpr*ox,dpr*oy);
});
canvas.onpointerdown=e=>{
 const r=14+k%4*3;
 const b=ball(Math.max(r,Math.min(W-r,(e.clientX-ox)/s)),0,r,++k);
 Body.setVelocity(b,{x:Math.sin(k*1.82)*2,y:3});
 root.dataset.moved="yes";
};
let remaining=0;
tick((time,dt)=>{
 remaining+=dt;
 while(remaining>=1/60){
   Engine.update(world,1000/60);
   remaining-=1/60;
 }
 ctx.clearRect(-ox/s,-oy/s,W+2*ox/s,H+2*oy/s);
 for(const {x,y,w,h,angle} of bars){
   ctx.save();ctx.translate(x,y);ctx.rotate(angle);
   ctx.beginPath();ctx.roundRect(-w/2,-h/2,w,h,8);
   ctx.fillStyle="#226478";ctx.fill();
   ctx.fillStyle="#43839a";ctx.beginPath();ctx.roundRect(-w/2,-h/2,w,h*.52,4);ctx.fill();
   ctx.restore();
 }
 for(const {position:{x,y},circleRadius:r,paint} of balls){
   const light=ctx.createRadialGradient(x-r*.36,y-r*.42,0,x-r*.27,y-r*.24,r*1.38);
   light.addColorStop(0,"#ffffffe0");light.addColorStop(.27,paint[0]);light.addColorStop(.96,paint[1]);
   ctx.fillStyle=light;ctx.beginPath();ctx.arc(x,y,r,0,Math.PI*2);ctx.fill();
 }
},60);
ready();
