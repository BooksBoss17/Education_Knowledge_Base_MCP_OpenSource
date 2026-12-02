"""Edit only the education server entry in WorkBuddy JSON or a DSH Cordis patch."""
import json
import yaml

NAME = "education-knowledge-base"


def pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("配置存在重复键，请先在宿主中检查。")
        result[key] = value
    return result


def mapping(node):
    if not isinstance(node, yaml.MappingNode):
        raise ValueError("DSH 的 MCP 配置应为映射，请检查设置。")
    return pairs((k.value, v) for k,v in node.value)


def insert(text, node, key, value):
    i = node.start_mark.index
    item = key + ": " + json.dumps(value, ensure_ascii=False)
    if node.flow_style:
        return text[:i+1] + item + (", " if node.value else "") + text[i+1:]
    return text[:i] + item + "\n" + " "*node.start_mark.column + text[i:]


def dsh_parts(text):
    root = yaml.compose(text)
    if root is None:
        return None,None,None,None
    if not isinstance(root,yaml.SequenceNode):
        raise ValueError("DSH 桌面 profile 应为补丁列表。")
    managers = [row for row in root.value if getattr(mapping(row).get("id"),"value","")=="mcp-manager"]
    if len(managers)>1:
        raise ValueError("DSH 配置有多个 mcp-manager 段，请在宿主中选择。")
    manager = managers[0] if managers else None
    config = mapping(manager).get("config") if manager else None
    servers = mapping(config).get("servers") if config else None
    # A referenced mapping can be shared with another plugin. Only edit literal mappings.
    for parent, child in ((root,manager),(manager,config),(config,servers)):
        if child and (child.start_mark.index < parent.start_mark.index or
                      text[child.start_mark.index:child.start_mark.index+1] == "&"):
            raise ValueError("MCP 段使用 YAML 锚点，请在 DSH 内处理。")
    return root,manager,config,servers


def current(client,text):
    if client == "WorkBuddy":
        value = json.loads(text,object_pairs_hook=pairs) if text.strip() else {}
        if not isinstance(value,dict) or not isinstance(value.get("mcpServers",{}),dict):
            raise ValueError("WorkBuddy 的 mcpServers 应为对象。")
        servers=value.get("mcpServers",{})
        if NAME in servers and not isinstance(servers[NAME],dict):
            raise ValueError("同名 MCP 登记格式无效，已保留原配置。")
        return servers.get(NAME)
    _,manager,_,servers=dsh_parts(text)
    if manager and getattr(mapping(manager).get("disabled"),"value","false").lower()!="false":
        raise ValueError("请在 DSH 设置中启用 MCP 服务器管理。")
    item = mapping(servers).get(NAME) if servers else None
    if item is None:
        return None
    try:
        record=yaml.safe_load(yaml.serialize(item))
        if not isinstance(record,dict):
            raise ValueError("DSH 中已有非标准同名登记，已保留。")
        return record
    except yaml.YAMLError:
        raise ValueError("该知识库登记包含自定义 YAML 表达式，请通过 DSH 查看。") from None


def edit(client,text,spec):
    existing=current(client,text)
    if existing==spec:
        return text
    if spec is not None and existing is not None:
        raise ValueError("已有同名服务，保留原配置。请核对已有连接。")
    if client=="WorkBuddy":
        value=json.loads(text,object_pairs_hook=pairs) if text.strip() else {}
        servers=value.setdefault("mcpServers",{})
        if spec is None:
            del servers[NAME]
        else:
            servers[NAME]=spec
        return json.dumps(value,ensure_ascii=False,indent=2)+"\n"
    root,manager,config,servers=dsh_parts(text)
    if spec is not None:
        data={NAME:spec}
        if manager is None:
            row={"id":"mcp-manager","config":{"servers":data}}
            if root and root.flow_style:
                i=root.start_mark.index+1
                return text[:i]+json.dumps(row,ensure_ascii=False)+(", " if root.value else "")+text[i:]
            return text.rstrip()+"\n- "+json.dumps(row,ensure_ascii=False)+"\n"
        if servers is not None:
            return insert(text,servers,NAME,spec)
        if config is not None:
            return insert(text,config,"servers",data)
        return insert(text,manager,"config",{"servers":data})
    entries=servers.value
    index=next(i for i,(k,_) in enumerate(entries) if k.value==NAME)
    key,value=entries[index]
    if len(entries)==1:
        start=servers.start_mark.index
        end=servers.end_mark.index
        tail="" if servers.flow_style else "\n"
        if not servers.flow_style and servers.end_mark.column:
            tail+=" "*servers.end_mark.column
        return text[:start]+"{}"+tail+text[end:]
    if servers.flow_style:
        a = key.start_mark.index if index<len(entries)-1 else entries[index-1][1].end_mark.index
        b = entries[index+1][0].start_mark.index if index<len(entries)-1 else value.end_mark.index
    else:
        a=key.start_mark.index-key.start_mark.column
        if index<len(entries)-1:
            next_key=entries[index+1][0].start_mark
            b=next_key.index-next_key.column
        else:
            # Our installed value is normally an inline map. Consume its line break,
            # leaving the next patch and its indentation intact.
            mark=value.end_mark
            b=mark.index if mark.column==0 else mark.index+(1 if text[mark.index:].startswith("\n") else 0)
    return text[:a]+text[b:]
