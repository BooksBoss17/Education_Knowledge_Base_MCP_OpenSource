
root.style.cssText="background:linear-gradient(146deg,#eef7ff,#dbeaff)";
const plot=document.createElement("div");
plot.style.cssText="width:100vw;height:100vh";
root.append(plot);
const chart=echarts.init(plot,null,{renderer:"svg"});
const labelStyle={color:"#536b99",fontFamily:"Microsoft YaHei UI,Arial",fontSize:12};
const series=[82,148,113,203,176,251,214];
chart.setOption({
 animation:!still&&!reduce,animationDuration:650,
 tooltip:{trigger:"axis",confine:true,transitionDuration:0,
    axisPointer:{lineStyle:{color:"#6483c7",width:1.5,type:"dashed"}},
    padding:10,borderWidth:0,textStyle:{...labelStyle,color:'#15324e',fontSize:14},
    formatter:ps=>ps[0].name+"　"+ps[0].value+" 单"},
 grid:{left:still?34:52,right:still?32:27,top:still?26:33,bottom:still?14:35},
 xAxis:{data:["周一","周二","周三","周四","周五","周六","周日"],boundaryGap:false,
    axisLine:{show:false},axisTick:{show:false},axisLabel:{...labelStyle,show:!still}},
 yAxis:{min:0,max:300,interval:100,axisLabel:{...labelStyle,show:!still,margin:17},
    splitLine:{lineStyle:{color:"#c1d8f6",type:"dashed"}}},
 series:[{name:"订单量",type:"line",smooth:.36,data:series,symbol:"circle",symbolSize:still?14:10,
    itemStyle:{color:"#ffffff",borderColor:"#155cdb",borderWidth:still?4:3},
    lineStyle:{width:still?7:3.8,color:"#175bdf",shadowColor:"#1c62dd41",shadowBlur:8,shadowOffsetY:5},
    areaStyle:{color:new echarts.graphic.LinearGradient(0,0,0,1,[{offset:0,color:"#3376f6ca"},{offset:1,color:"#92c9ff12"}])},
    emphasis:{scale:1.28,itemStyle:{color:"#fca941"}},label:{show:!still,color:"#0c4dc3",fontWeight:"bold",fontSize:13,position:"top"}}]
});
let compact=null;
size((w,h)=>{
 const next=w<380||h<170;
 chart.resize();
 if(!still&&compact!==next){
   compact=next;
   chart.setOption({series:[{label:{show:!compact}}]});
 }
});
plot.addEventListener("pointermove",()=>{root.dataset.moved="yes"});
ready();
