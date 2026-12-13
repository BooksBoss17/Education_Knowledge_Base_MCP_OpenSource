"""Read cached chart series in DrawingML. Do not run Excel or open linked workbooks."""
from __future__ import annotations

import math
from ppt_native_draw import tag, yes, color

MAX_POINTS=4096
MAX_SERIES=32
KINDS={"barChart":"column","lineChart":"line","pieChart":"pie","doughnutChart":"doughnut",
       "areaChart":"area","scatterChart":"scatter","bar3DChart":"column","pie3DChart":"pie",
       "line3DChart":"line","area3DChart":"area"}


def _clean(text):
    return str(text or "").replace("\t"," ").replace("\n"," ").replace("\r"," ").strip()


def _setting(node,path,fallback=None):
    child=node.find(path)
    return child.get("val",fallback) if child is not None else fallback


def _ink(node,theme,default):
    fill=node.find("./{*}spPr/{*}solidFill")
    if fill is None:fill=node.find("./{*}spPr/{*}ln/{*}solidFill")
    return color(fill[0],theme)[0] if fill is not None and len(fill) else default


def _points(node,numeric=False):
    if node is None:return {}
    values={}
    for p in node.findall(".//{*}pt"):
        idx=p.get("idx","")
        if not idx.isdecimal() or len(idx)>6 or int(idx)>=MAX_POINTS:raise ValueError("数据点过多")
        val=_clean(p.findtext("{*}v"))
        if numeric and val:
            if val in ("#N/A","#DIV/0!","#REF!","#VALUE!","#NUM!"):val=""
            elif not math.isfinite(float(val)) or abs(float(val))>1e100:raise ValueError("数值超限")
        values.setdefault(int(idx),val)
    return values


def _title(node):
    if node is None:return ""
    parts="".join(t.text or "" for t in node.findall(".//{*}t"))
    return _clean(parts or node.findtext(".//{*}v"))[:300]


def chart(root,obj,theme,warn):
    plot=root.find("./{*}chart/{*}plotArea")
    if plot is None:return False
    series=[];kinds=[];labels={};point_colors={};count=0;stacked=False
    palette=["#"+theme.get("accent"+str(i),"286BD8") for i in range(1,7)]
    for graph in plot:
        if not graph.findall("{*}ser"):continue
        name=tag(graph)
        kind=KINDS.get(name)
        if kind=="column" and _setting(graph,"{*}barDir")=="bar":kind="bar"
        if not kind:
            warn("图表 "+name[:35]+" 以所含数据的折线图展示。")
            kind="line"
        if "3D" in name:warn("三维图表使用二维视图，保留图表数据。")
        group=_setting(graph,"{*}grouping")
        if group=="percentStacked":warn("百分比堆积图改为按原始数值堆积。")
        if group in ("stacked","percentStacked"):stacked=True
        for item in graph.findall("{*}ser"):
            if len(series)>=MAX_SERIES:raise ValueError("数据系列过多")
            cat=item.find("{*}cat")
            if cat is None:cat=item.find("{*}xVal")
            val=item.find("{*}val")
            if val is None:val=item.find("{*}yVal")
            cats=_points(cat)
            points=_points(val,True)
            if not points:raise ValueError("缺少图表缓存数据")
            for i,category in cats.items():
                if i in labels and labels[i]!=category:raise ValueError("各系列使用不同的分类轴")
                labels[i]=category
            count=max(count,max(points)+1,max(cats,default=-1)+1)
            if count*(len(series)+1)>16000:raise ValueError("图表过大")
            label=_title(item.find("{*}tx"))
            ink=_ink(item,theme,palette[len(series)%len(palette)])
            if kind in ("pie","doughnut"):
                for point in item.findall("{*}dPt"):
                    i=_setting(point,"{*}idx","")
                    if i.isdecimal() and len(i)<6 and int(i)<MAX_POINTS:
                        point_colors[i]=_ink(point,theme,palette[int(i)%len(palette)])
            series.append((label,ink,points))
            kinds.append(kind)
    if not count or not series:return False
    kind=kinds[0]
    if len(set(kinds))>1 or kind in ("pie","doughnut") and len(series)>1:
        kind="column"
        warn("组合图表改用分组柱形图，保留各系列数值。")
    if stacked and kind not in ("bar","column"):
        warn("堆积曲线改为各系列分别绘制。")
        stacked=False
    rows=["\t".join([labels.get(i,str(i+1))]+[values.get(i,"") for _,_,values in series]) for i in range(count)]
    text="\n".join(rows)
    if len(text)>180000:raise ValueError("图表文本过长")
    header=_title(root.find("./{*}chart/{*}title"))
    legend=root.find("./{*}chart/{*}legend") is not None
    labels_enabled=any(yes(v.get("val","1")) for v in plot.findall(".//{*}dLbls/{*}showVal"))
    info={"kind":kind,"title":header,"series":[s for s,_,_ in series],
          "colors":[c for _,c,_ in series],"palette":palette,"pointColors":point_colors,
          "legend":legend,"values":labels_enabled,"stacked":stacked}
    obj.update(type="chart",text=text,pptChart=info,color="#24395A",fill=_ink(root,theme,"transparent"),
               font="Microsoft YaHei",size=max(8,min(18,obj["h"]*.045)))
    return True
