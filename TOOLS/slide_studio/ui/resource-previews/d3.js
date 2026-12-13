
const W=640,H=still?246:348;
root.style.background="radial-gradient(ellipse at 43% 45%,#f9f6ff,#e1dbff)";
const svg=d3.select(root).append("svg").attr("viewBox","0 0 "+W+" "+H).style("width","100vw").style("height","100vh");
const defs=svg.append("defs");
const colors=[["#7952dc","#532aba"],["#78b6ff","#2768db"],["#fe967f","#dc445f"],["#42d6cc","#039997"]];
colors.forEach(([a,b],i)=>{
 const g=defs.append("linearGradient").attr("id","node"+i).attr("x2",".76").attr("y2","1");
 g.append("stop").attr("stop-color",a);g.append("stop").attr("offset",1).attr("stop-color",b);
});
const hubs=[[312,0,43,0,"创意"],[138,-44,34,1,"策划"],[475,-38,33,2,"设计"],[386,70,30,3,"发布"]];
const list=hubs.concat([
 [62,15,15,1],[187,40,20,1],[215,-79,14,1],[69,-82,12,1],[113,71,10,1],
 [551,26,20,2],[521,-91,11,2],[592,-25,13,2],[408,-86,14,2],
 [494,68,15,3],[296,87,13,3],[446,97,10,3],[345,-81,11,0],[234,4,10,0]
]);
const nodes=list.map(([x,y,r,c,label],i)=>({i,x,y:H/2+y*(still?.91:1.22),r,c,label}));
const links=[[0,1],[0,2],[0,3],[1,4],[1,5],[1,6],[1,7],[4,7],[4,8],[5,8],[2,9],[2,10],[2,11],[9,11],[2,12],[3,13],[3,14],[3,15],[13,9],[13,15],[0,16],[16,12],[0,17],[17,6],[17,5]].map(([a,b])=>({source:nodes[a],target:nodes[b],length:Math.hypot(nodes[a].x-nodes[b].x,nodes[a].y-nodes[b].y)}));
const lines=svg.append("g").selectAll("line").data(links).join("line").attr("stroke","#a597db").attr("stroke-width",d=>d.source.i===0?3.5:2.3);
const circles=svg.selectAll("g.bubble").data(nodes).join("g").attr("class","bubble").style("cursor","grab");
circles.append('circle').attr("r",d=>d.r+3).attr("fill","#ffffff");
circles.append('circle').attr("r",d=>d.r).attr("fill",d=>"url(#node"+d.c+")");
if(!still)circles.append("text").attr("text-anchor","middle").attr("dy",".34em").style("font","600 17px Microsoft YaHei UI,sans-serif").attr("fill","white").text(d=>d.label||"");
function paint(){
 for(const point of nodes){point.x=Math.max(point.r+6,Math.min(W-6-point.r,point.x));point.y=Math.max(point.r+6,Math.min(H-point.r-6,point.y))}
 circles.attr("transform",d=>"translate("+d.x+","+d.y+")");
 lines.attr("x1",d=>d.source.x).attr("y1",d=>d.source.y).attr("x2",d=>d.target.x).attr("y2",d=>d.target.y);
}
const engine=d3.forceSimulation(nodes).force("links",d3.forceLink(links).distance(d=>d.length).strength(.48))
 .force("charge",d3.forceManyBody().strength(-97)).force("center",d3.forceCenter(320,H/2))
 .force("avoid",d3.forceCollide(d=>d.r+7)).on("tick",paint);
if(still)engine.stop();
circles.call(d3.drag().on("start",(e,d)=>{root.dataset.moved="yes";d.fx=d.x;d.fy=d.y;engine.alphaTarget(.28).restart()})
 .on("drag",(e,d)=>{d.fx=e.x;d.fy=e.y})
 .on("end",(e,d)=>{d.fx=null;d.fy=null;engine.alphaTarget(0)}));
paint();ready();
