"""无线设置的设备端原生事务；只返回白名单，不把密码或配置正文带回电脑。"""
import json
from .command_builder import quote_argument
from .signal_commands import _LUA_BINS
from .wireless_options import IFACE_KEYS, RADIO_KEYS
from .uci_booleans import NETIFD_BOOL_LUA
from .wireless_capabilities import CAPABILITIES_LUA, RADIO_SETTINGS, IFACE_SETTINGS
from .wireless_bridge_commands import BRIDGE
from .wireless_bridge_status import STATUS
from .wireless_bridge_toggle import TOGGLE
from .wireless_delete_commands import DELETE
from .wireless_identity_commands import IDENTITY
from .pending_config_commands import PENDING
from .save_only_commands import SAVE_ONLY
from .wireless_runtime_commands import STA_AUTH_STATUS, WIRELESS_RUNTIME
from .common_settings_commands import COMMON_SETTINGS
from .checked_apply_commands import CHECKED_APPLY, CHECKED_ACTIONS
from .orphan_interface_commands import ORPHANS
from .relocation_commands import RELOCATION
from .wireless_scan_commands import SCAN
from .tool_runtime_probe import TOOL_RUNTIME_SH

BOOT = r'''
local j_ok,json=pcall(require,"luci.jsonc")
local u_ok,uci=pcall(require,"uci")
local b_ok,ubus=pcall(require,"ubus")
if not (j_ok and u_ok and b_ok) then
 io.write('{"ok":false,"code":"dependencies"}'); return
end
local req=json.parse(arg[1])
local bus=ubus.connect()
local function fail(code) error({code=code},0) end
if not bus then io.write('{"ok":false,"code":"runtime"}');return end
local function rpc(object,method,args)
 local value,err=bus:call(object,method,args or {})
 if err then fail("rpc_"..object.."_"..method.."_"..tostring(err)) end
 return value or {}
end
local function optional(object,method,args)
 local value,err=bus:call(object,method,args or {})
 return not err and type(value)=="table" and value or {}
end
local function name(v) return type(v)=="string" and v:match("^[%w_]+$") end
local function q(v) return "'"..tostring(v):gsub("'","'\\''").."'" end
local function read(command)
 local p=io.popen(command.." 2>/dev/null")
 if not p then fail("read") end
 local value=p:read("*a") or "";p:close();return value
end
local function revision()
 local result={}
 for _,config in ipairs({"wireless","network","firewall"}) do
  local path="/etc/config/"..config
  local f=read("test ! -L "..path.." && sha256sum "..path):match("^(%x+)")
  if not f or #f~=64 then fail("read") end
  result[#result+1]=f
 end
 return table.concat(result)
end
local function clean(readonly)
 local c=uci.cursor()
 for _,config in ipairs({"wireless","network","firewall"}) do
  if not c:load(config) then fail("read") end
  local changes=c:changes(config)
  if type(changes)~="table" or (not readonly and next(changes)) then fail("pending") end
 end
 return c
end
local function fields(s,keys)
 local out={}
 for _,k in ipairs(keys) do
  if type(s[k])=="string" or type(s[k])=="table" then out[k]=s[k] end
 end
 return out
end
__CAPABILITIES__
local sid,set,add
__BRIDGE_HELPERS__
__BRIDGE_STATUS__
local function inspect(readonly)
 local c=clean(readonly);local before=revision()
 local status=rpc("network.wireless","status",{})
 local validation=optional("network.wireless","get_validate",{})
 local radios,rows,networks,zones,active={},{},{},{},{}
 local runtime_macs={}
 c:foreach("network","interface",function(s)
  local out=fields(s,{"proto","ipaddr","netmask","gateway","dns","metric","device","type","rm_owner","network","rm_dhcp_backup","hostname"})
  out.name=s[".name"];networks[#networks+1]=out
 end)
 c:foreach("firewall","zone",function(s)
  zones[#zones+1]={section=s[".name"],name=s.name,network=s.network,masq=s.masq,input=s.input,output=s.output,forward=s.forward}
 end)
 c:foreach("wireless","wifi-device",function(s)
  if not name(s[".name"]) then fail("radio") end
  local phy=optional("iwinfo","phyname",{section=s[".name"]}).phyname or ""
  local rs=status[s[".name"]] or {};local ifnames={}
  local complete=type(rs.up)=="boolean" and rs.pending==false and type(rs.interfaces)=="table"
  for _,iface in ipairs(type(rs.interfaces)=="table" and rs.interfaces or {}) do
   if type(iface)~="table" or type(iface.section)~="string" or type(iface.ifname)~="string" or not iface.ifname:match("^[%w_.:%-]+$") then complete=false
   else
    ifnames[#ifnames+1]=iface.ifname
    local ds=optional("network.device","status",{name=iface.ifname})
    if type(ds.up)~="boolean" then complete=false end
    local mac=runtime_mac(iface.ifname)
    if type(iface.section)=="string" and mac then runtime_macs[iface.section]=mac end
    if rs.up==true and not rs.pending and ds.up==true then active[#active+1]=iface.section end
   end
  end
  local caps=""
  if type(phy)=="string" and phy:match("^phy%d+$") then caps=read("iw phy "..q(phy).." info") else phy="" end
  local device=ifnames[1] or phy
  local info=device~="" and optional("iwinfo","info",{device=device}) or {}
  local out=fields(s,{"type","band","hwmode","channel","htmode","country","txpower",__RADIO_KEYS__,"disabled"})
  out.name=s[".name"];out.phy=phy;out.interfaces=ifnames;out.runtime_up=rs.up==true;out.runtime_pending=rs.pending==true;out.runtime_complete=complete;out.capabilities=caps:sub(1,32768)
  out.channels=optional("iwinfo","freqlist",{device=device}).results or {}
  out.powers=optional("iwinfo","txpowerlist",{device=device}).results or {}
  out.countries=optional("iwinfo","countrylist",{device=device}).results or {}
  out.htmodes=info.htmodes or {}
  out.option_support=option_support(validation[s[".name"]])
  radios[#radios+1]=out
 end)
 c:foreach("wireless","wifi-iface",function(s)
  local out=fields(s,{"ssid","mode","device","network","encryption","hidden","isolate","maxassoc","description","rm_bridge","rm_wds_backup","rm_suspended","rm_identity_backup","macaddr","ifname","disabled","bssid","wmm","ieee80211w","dtim_period",__IFACE_KEYS__})
  out.runtime_mac=runtime_macs[s[".name"]]
  out.section=s[".name"];out.has_key=type(s.key)=="string" and #s.key>0
  rows[#rows+1]=out
 end)
 if before~=revision() then fail("changed") end
 return {revision=before,dhcp_revision=dhcp_revision(),radios=radios,rows=rows,networks=networks,zones=zones,active=active}
end

local function management_path()
 local c=uci.cursor()
 if not c:load("wireless") then fail("read") end
 local out={}
 for radio,rs in pairs(rpc("network.wireless","status",{})) do
  if name(radio) and type(rs)=="table" and rs.up==true and not rs.pending then
   for _,iface in ipairs(rs.interfaces or {}) do
    local row=type(iface.section)=="string" and c:get_all("wireless",iface.section) or nil
    if row and (row.mode=="ap" or row.mode=="sta") and row.device==radio and type(iface.ifname)=="string" and iface.ifname:match("^[%w_.:%-]+$") then
     local device=optional("network.device","status",{name=iface.ifname})
     if device.up==true then
      out[#out+1]={section=iface.section,radio=radio,interface=iface.ifname,mode=row.mode}
      if #out>512 then fail("response") end
     end
    end
   end
  end
 end
 local target=name(req.radio) and optional("iwinfo","phyname",{section=req.radio}).phyname or ""
 return {interfaces=out,target_phy=type(target)=="string" and target or ""}
end
local function session()
 local value=rpc("session","create",{timeout=300})
 local sid=value.ubus_rpc_session
 if type(sid)~="string" or not sid:match("^%x+$") or #sid~=32 then fail("session") end
 local ok,err=pcall(function()
  local objects={{"wireless","read"},{"wireless","write"},{"network","read"},{"network","write"},{"firewall","read"},{"firewall","write"},{"dhcp","read"},{"dhcp","write"}}
  if req.relocation==true then objects[#objects+1]={"system","read"};objects[#objects+1]={"system","write"} end
  rpc("session","grant",{ubus_rpc_session=sid,scope="uci",objects=objects})
 end)
 if not ok then optional("session","destroy",{ubus_rpc_session=sid});error(err,0) end
 return {sid=sid}
end
sid=function()
 if type(req.sid)~="string" or #req.sid~=32 or not req.sid:match("^%x+$") then fail("session") end
 return req.sid
end
set=function(config,section,values)
 if not name(section) then fail("section") end
 rpc("uci","set",{ubus_rpc_session=sid(),config=config,section=section,values=values})
end
add=function(config,kind,section,values)
 if not name(section) then fail("section") end
 rpc("uci","add",{ubus_rpc_session=sid(),config=config,type=kind,name=section,values=values})
end
__IDENTITY__
__PENDING__
__SAVE_ONLY__
__WIRELESS_RUNTIME__
__COMMON_SETTINGS__
__CHECKED_APPLY__
local function stage()
 local c=clean()
 if revision()~=req.revision then fail("changed") end
 local v=req.values;local radio=v.radio
 if not name(radio) or c:get("wireless",radio)~="wifi-device" then fail("radio") end
 if type(req.token)~="string" or not req.token:match("^%x+$") or #req.token~=16 then fail("session") end
 local section=v.section~="" and v.section or ("wb_"..req.token)
 if not name(section) then fail("section") end
 local old=c:get_all("wireless",section)
 if v.section~="" and (not old or old.mode~=v.mode or old.device~=radio) then fail("changed") end
 if v.section=="" and old then fail("changed") end
 local opts=v.options or {}
 if v.mode=="ap" and opts.recommended_auto==true then
  local stations={}
  c:foreach("wireless","wifi-iface",function(w)
   if w.device==radio and w.mode=="sta" then
    if netifd_bool(w.disabled,false)~=true or type(w[".name"])~="string" then fail("changed") end
    stations[w[".name"]]=true
   end
  end)
  if next(stations) then
   local rs=rpc("network.wireless","status",{})[radio] or {}
   if type(rs.up)~="boolean" or rs.pending~=false or type(rs.interfaces)~="table" then fail("changed") end
   for _,iface in ipairs(rs.interfaces) do
    if type(iface)~="table" or type(iface.section)~="string" or type(iface.ifname)~="string" or not iface.ifname:match("^[%w_.:%-]+$") then fail("changed") end
    local ds=optional("network.device","status",{name=iface.ifname})
    if type(ds.up)~="boolean" or (stations[iface.section] and rs.up==true and ds.up==true) then fail("changed") end
   end
  end
 end
 local shared_station=not req.temporary and v.mode=="sta" and old and identity_shared_edit(c,old,section,opts)
 if not req.temporary and old and ((old.rm_bridge and opts.bridge_mode=="wds") or (old.rm_wds_backup and opts.bridge_mode=="relayd")) then fail("bridge_transition") end

 if old and old.rm_wds_backup and not req.temporary and opts.bridge_mode~="wds" then
  if old.rm_suspended~="1" then restore_dhcp(c,old.rm_wds_backup) end;remove("wireless",section,"rm_wds_backup")
 end
 if old and old.rm_bridge and not shared_station and not req.temporary and opts.bridge_mode~="relayd" then restore_bridge(c,old,false) end
 local preserve_network=v.mode=="sta" and old and not req.temporary and opts.preserve_network==true
 local bridged=v.mode=="sta" and not req.temporary and opts.bridge_mode=="wds"
 local network=(old and old.rm_wds_backup and not bridged and not req.temporary and ("wbnet_"..req.token)) or (preserve_network and old.network) or (bridged and opts.network) or (v.mode=="ap" and opts.network) or (old and old.network) or (v.mode=="ap" and "lan" or ("wbnet_"..req.token))
 if preserve_network then
  local original=identity_words(old.network)
  if #original==0 then fail("network") end
  if opts.preserve_networks then
   if #opts.preserve_networks~=#original then fail("changed") end
   for i,n in ipairs(original) do if opts.preserve_networks[i]~=n then fail("changed") end end
  elseif #original~=1 then fail("network") end
  network=original[1]
  if opts.bind_network then
   if netifd_bool(old.wds,false)~=false or old.rm_bridge or old.rm_wds_backup or opts.bind_network=="lan" or opts.bind_network=="loopback" or c:get("network",opts.bind_network)~="interface" then fail("network") end
   network=opts.bind_network
  end
 elseif type(network)=="table" and #network==1 then network=network[1] end
 if v.mode=="sta" and old and not bridged and not shared_station and not preserve_network then
  if network=="lan" or network=="loopback" then fail("shared_network") end
  c:foreach("wireless","wifi-iface",function(s)
   if s[".name"]~=section then
    local ns=type(s.network)=="table" and s.network or {s.network}
    for _,n in ipairs(ns) do if n==network then fail("shared_network") end end
   end
  end)
 end
 if type(network)=="table" and v.mode=="ap" then
  if #network==0 then fail("network") end
  for _,n in ipairs(network) do if not name(n) or c:get("network",n)~="interface" then fail("network") end end
 elseif type(network)~="string" or not name(network) then fail("network") end
 local wf={ssid=v.ssid,mode=v.mode,device=radio,network=network,disabled=req.save_only==true and "1" or "0"}
 if preserve_network then
  local existing_wds=netifd_bool(old.wds,false)
  if existing_wds==nil or existing_wds~=bridged then fail("changed") end
  wf.network=opts.bind_network or old.network
  wf.encryption=opts.encryption or old.encryption or "psk2"
  wf.description=v.label
  if opts.bssid and opts.bssid~="" then wf.bssid=opts.bssid end
 elseif v.mode=="ap" then
  if opts.macaddr~=nil then
   if not identity_mac(opts.macaddr) then fail("identity") end
   identity_unique(c,section,opts.macaddr)
   wf.macaddr=opts.macaddr
  end
  if type(network)~="table" and c:get("network",network)~="interface" then fail("network") end
  wf.encryption=opts.encryption or (old and old.encryption) or "psk2"
  for _,k in ipairs({"hidden","isolate","maxassoc","wmm","ieee80211w","dtim_period",__IFACE_KEYS__}) do if opts[k]~=nil then wf[k]=opts[k] end end
  if opts.maclist then
   wf.maclist={};for address in opts.maclist:gmatch("%S+") do wf.maclist[#wf.maclist+1]=address end
  end
  local rf={}
  for _,k in ipairs({"channel","htmode","country","txpower",__RADIO_KEYS__}) do if opts[k]~=nil then rf[k]=opts[k] end end
  if next(rf) then set("wireless",radio,rf) end
 elseif bridged then
  if c:get("network",network)~="interface" then fail("network") end
  wf.encryption=opts.encryption or (old and old.encryption) or "psk2"
  wf.description=v.label;wf.wds="1"
  check_downstream(c,network,section,nil)
  if old and old.rm_wds_backup and old.rm_suspended~="1" then verify_dhcp_disabled(c,old.rm_wds_backup) end
  if old and old.rm_wds_backup and old.network~=network then fail("bridge_retarget") end
  wf.rm_wds_backup=old and old.rm_suspended~="1" and old.rm_wds_backup or disable_dhcp(c,network,req.token)
  if req.save_only==true and old and old.rm_wds_backup and old.rm_suspended~="1" then restore_dhcp(c,old.rm_wds_backup) end
  if opts.bssid and opts.bssid~="" then wf.bssid=opts.bssid end
  if opts.channel then set("wireless",radio,{channel=opts.channel}) end
 else
  if opts.channel then set("wireless",radio,{channel=opts.channel}) end
  wf.encryption=opts.encryption or (old and old.encryption) or "psk2"
  wf.description=v.label
  if opts.bssid and opts.bssid~="" then wf.bssid=opts.bssid end
  if shared_station then
   wf.rm_bridge=old.rm_bridge
  else
   local nf={proto=req.temporary and "none" or (opts.proto or (old and c:get("network",network,"proto")) or "dhcp")}
   if not req.temporary then
    for _,k in ipairs({"ipaddr","netmask","gateway","metric"}) do if opts[k] then nf[k]=opts[k] end end
    if opts.dns and opts.dns~="" then
     nf.dns={};for address in opts.dns:gmatch("%S+") do nf.dns[#nf.dns+1]=address end
    end
   end
   if c:get("network",network)=="interface" then set("network",network,nf)
   else nf.rm_owner=section;add("network","interface",network,nf) end
   if not req.temporary then
    if opts.bridge_mode=="relayd" then wf.rm_bridge=stage_relay(c,opts,network,section,req.token,old) end
    local found=false
    c:foreach("firewall","zone",function(z)
     local members=type(z.network)=="table" and z.network or {}
     if type(z.network)=="string" then for n in z.network:gmatch("%S+") do members[#members+1]=n end end
     local updated={};for _,n in ipairs(members) do if n~=network then updated[#updated+1]=n end end
     if z.name==(opts.zone or "wan") then
      found=true;updated[#updated+1]=network
     end
     if #updated~=#members or z.name==(opts.zone or "wan") then set("firewall",z[".name"],{network=updated}) end
    end)
    if not found then fail("zone") end
   end
  end
 end
 if v.mode=="sta" and opts.ieee80211w~=nil then wf.ieee80211w=opts.ieee80211w end
 if v.mode=="sta" and opts.ifname~=nil then
  if opts.ifname=="" then remove("wireless",section,"ifname") else wf.ifname=opts.ifname end
 end
 if v.password~="" then wf.key=v.password end
 if wf.encryption~="none" and wf.encryption~="owe" and v.password=="" and not (old and type(old.key)=="string" and #old.key>0) then fail("password") end
 if shared_station then wf.rm_suspended=old.rm_suspended
 elseif req.save_only==true and (wf.rm_bridge or wf.rm_wds_backup) then wf.rm_suspended="1"
 elseif old and old.rm_suspended and not req.temporary then remove("wireless",section,"rm_suspended") end
 if v.mode=="sta" and not req.temporary and not bridged and old and old.wds~=nil then
  remove("wireless",section,"wds")
 end
 if old then set("wireless",section,wf) else add("wireless","wifi-iface",section,wf) end
 local expected_mac=v.mode=="ap" and (opts.macaddr or (old and identity_mac(old.macaddr) and old.macaddr)) or nil
 if v.mode=="sta" and not req.temporary then expected_mac=stage_identity(c,old,section,network,opts,bridged) end
 if v.mode=="sta" and old and opts.bssid=="" and old.bssid then
  rpc("uci","delete",{ubus_rpc_session=sid(),config="wireless",section=section,option="bssid"})
 end
 if v.mode=="sta" and not req.temporary and not bridged and not shared_station and not preserve_network then
  local original=c:get_all("network",network) or {}
  for _,key in ipairs({"ipaddr","netmask","gateway","dns"}) do
   local clear=(key=="dns" and opts.dns=="") or (opts.proto=="dhcp" and key~="dns")
   if clear and original[key] then rpc("uci","delete",{ubus_rpc_session=sid(),config="network",section=network,option=key}) end
  end
  if opts.dns~=nil then set("network",network,{peerdns=opts.dns=="" and "1" or "0"}) end
 end
 if (wf.encryption=="none" or wf.encryption=="owe") and old and old.key then
  rpc("uci","delete",{ubus_rpc_session=sid(),config="wireless",section=section,option="key"})
 end
 -- Verification temporarily stops this radio's business; rollback restores original values.
 c:foreach("wireless","wifi-iface",function(s)
  if req.save_only~=true and s.device==radio and s[".name"]~=section and (req.temporary or (v.mode=="sta" and s.mode=="sta")) then
   set("wireless",s[".name"],{disabled="1"})
  end
 end)
 if req.save_only~=true then set("wireless",radio,{disabled="0"}) end
 if revision()~=req.revision then fail("changed") end
 local unchanged=false
 if req.save_only~=true then unchanged=apply_staged() end
 return {section=section,network=network,expected_mac=expected_mac,unchanged=unchanged}
end
local function saved_fail(field,actual,expected)
 error({code="unconfirmed",verification=field,actual_type=type(actual),expected_type=type(expected)},0)
end
local function saved_status()
 local c=clean();local before=revision();local v=req.values or {};local opts=v.options or {}
 local row=c:get_all("wireless",req.section)
 if not row then saved_fail("iface.exists",row,{}) end
 if row.mode~=v.mode then saved_fail("iface.mode",row.mode,v.mode) end
 if row.device~=v.radio then saved_fail("iface.device",row.device,v.radio) end
 if row.ssid~=v.ssid then saved_fail("iface.ssid",row.ssid,v.ssid) end
 if row.disabled~=(req.save_only==true and "1" or "0") then saved_fail("iface.disabled",row.disabled,req.save_only==true and "1" or "0") end
 if v.password~="" and row.key~=v.password then saved_fail("iface.key",row.key,v.password) end
 local keys=v.mode=="ap" and {"macaddr","encryption","hidden","isolate","maxassoc","wmm","ieee80211w","dtim_period",__IFACE_KEYS__} or {"encryption","bssid","ieee80211w","ifname"}
 for _,key in ipairs(keys) do
  if opts[key]~=nil and not ((key=="bssid" or key=="ifname") and opts[key]=="") and key~="maclist" and row[key]~=opts[key] then saved_fail("iface."..key,row[key],opts[key]) end
 end
 if v.mode=="ap" then
  if opts.network and row.network~=opts.network then saved_fail("iface.network",row.network,opts.network or req.network) end
  if opts.maclist then
   local wanted={};for address in opts.maclist:gmatch("%S+") do wanted[#wanted+1]=address:lower() end
   local actual=type(row.maclist)=="table" and row.maclist or {row.maclist}
   if #wanted~=#actual then saved_fail("iface.maclist",row.maclist,{}) end
   for i,address in ipairs(wanted) do if type(actual[i])~="string" or actual[i]:lower()~=address then saved_fail("iface.maclist",row.maclist,{}) end end
  end
 end
 if v.mode=="sta" then
  local shared_station=identity_shared_edit(c,row,req.section,opts)
  if row.description~=v.label then saved_fail("iface.description",row.description,v.label) end
  if opts.bind_network then
   if row.network~=opts.bind_network then saved_fail("iface.network",row.network,opts.bind_network) end
  elseif opts.preserve_networks then
   local current=identity_words(row.network)
   if #current~=#opts.preserve_networks then saved_fail("iface.network",row.network,opts.preserve_networks) end
   for i,n in ipairs(current) do if n~=opts.preserve_networks[i] then saved_fail("iface.network",row.network,opts.preserve_networks) end end
  elseif type(row.network)=="table" then
   if #row.network~=1 or row.network[1]~=req.network then saved_fail("iface.network",row.network,req.network) end
  elseif row.network~=req.network then saved_fail("iface.network",row.network,req.network) end
  if opts.bssid=="" and row.bssid then saved_fail("iface.bssid",row.bssid,nil) end
  if opts.ifname=="" and row.ifname then saved_fail("iface.ifname",row.ifname,nil) end
  if req.expected_mac and row.macaddr~=req.expected_mac then saved_fail("iface.macaddr",row.macaddr,req.expected_mac or opts.macaddr) end
  if opts.identity_action=="default" and row.macaddr then saved_fail("iface.macaddr",row.macaddr,nil) end
  if opts.hostname and c:get("network",req.network,"hostname")~=opts.hostname then saved_fail("network.hostname",c:get("network",req.network,"hostname"),opts.hostname) end
  if opts.bridge_mode~="wds" and not opts.preserve_network then
   for _,key in ipairs({"proto","ipaddr","netmask","gateway","metric"}) do
    if opts[key]~=nil and c:get("network",req.network,key)~=opts[key] then saved_fail("network."..key,c:get("network",req.network,key),opts[key]) end
   end

   local member,invalid=false,false
   c:foreach("firewall","zone",function(zone)
    local members=type(zone.network)=="table" and zone.network or {}
    if type(zone.network)=="string" then
     for item in zone.network:gmatch("%S+") do members[#members+1]=item end
    end
    for _,item in ipairs(members) do
     if item==req.network then
      if zone.name~=(opts.zone or "wan") or member then invalid=true end
      member=true
     end
    end
   end)
   if not member or invalid then saved_fail("firewall.zone",member,true) end
   if opts.dns~=nil and not shared_station then
    local net=c:get_all("network",req.network) or {}
    if net.peerdns~=(opts.dns=="" and "1" or "0") then saved_fail("network.peerdns",net.peerdns,opts.dns=="" and "1" or "0") end
    local wanted,actual={},{}
    for address in opts.dns:gmatch("%S+") do wanted[#wanted+1]=address end
    if type(net.dns)=="table" then actual=net.dns
    elseif type(net.dns)=="string" then
     for address in net.dns:gmatch("%S+") do actual[#actual+1]=address end
    elseif net.dns~=nil then saved_fail("network.dns",net.dns,{}) end
    if #wanted==0 and net.dns~=nil then saved_fail("network.dns",net.dns,{}) end
    if #wanted~=#actual then saved_fail("network.dns",net.dns,{}) end
    for i,address in ipairs(wanted) do if actual[i]~=address then saved_fail("network.dns",net.dns,{}) end end
   end
  end
 end
 for _,key in ipairs({"channel","htmode","country","txpower",__RADIO_KEYS__}) do
  if opts[key]~=nil and c:get("wireless",v.radio,key)~=opts[key] then saved_fail("radio."..key,c:get("wireless",v.radio,key),opts[key]) end
 end
 clean()
 if before~=revision() then fail("changed") end
 return {saved=true}
end
local function status()
 local rs=rpc("network.wireless","status",{})[req.radio] or {}
 local evidence={}
 if type(rs.up)=="boolean" then evidence.radio_up=rs.up end
 if type(rs.pending)=="boolean" then evidence.runtime_pending=rs.pending end
 if type(rs.disabled)=="boolean" then evidence.radio_disabled=rs.disabled end
 if type(rs.retry_setup_failed)=="boolean" then evidence.retry_setup_failed=rs.retry_setup_failed end
 local function observed(value)
  for key,item in pairs(evidence) do value[key]=item end
  return value
 end
 local iface=nil
 for _,v in ipairs(rs.interfaces or {}) do if v.section==req.section then iface=v.ifname end end
 evidence.interface_present=type(iface)=="string"
 if type(iface)~="string" or not iface:match("^[%w_.:%-]+$") or rs.pending or rs.up~=true then return observed({ready=false,reason="wireless_interface_pending"}) end
 local loaded=uci.cursor()
 if not loaded:load("wireless") then return observed({ready=false,configuration_pending=true}) end
 local loaded_ok,loaded_reason=wireless_loaded(loaded,rs,req.section)
 if not loaded_ok then return observed({ready=false,configuration_pending=true,reason=loaded_reason}) end
 if req.mode=="ap" then
  local c=uci.cursor()
  if not c:load("wireless") then return observed({ready=false}) end
  local expected=req.expected_mac or c:get("wireless",req.section,"macaddr")
  if identity_mac(expected) then
   local actual=runtime_mac(iface)
   if type(actual)~="string" or actual:lower()~=expected:lower() then return observed({ready=false,identity_pending=true}) end
  end
  local ready=ap_ready(bus,iface,c:get("wireless",req.section,"ssid"),evidence)
  if not ready and evidence.cac_active~=true then
   for _,v in ipairs(rs.interfaces or {}) do
    local other=v.ifname
    if type(other)=="string" and other~=iface and other:match("^[%w_.:%-]+$") and type(v.section)=="string" and c:get("wireless",v.section,"mode")=="ap" then
     local sibling={}
     ap_ready(bus,other,c:get("wireless",v.section,"ssid"),sibling)
     if sibling.cac_active==true then
      for _,k in ipairs({"cac_active","cac_seconds","cac_seconds_left","cac_event"}) do
       if sibling[k]~=nil then evidence[k]=sibling[k] end
      end
      break
     end
    end
   end
  end
  return observed({ready=ready,reason=not ready and "wireless_ap_pending" or nil})
 end
 if req.expected_mac and req.expected_mac~="" then
  local actual=runtime_mac(iface)
  if type(actual)~="string" or actual:lower()~=req.expected_mac:lower() then return observed({ready=false,identity_pending=true}) end
 end
 if req.require_connection==false then return observed({ready=true,association_not_required=true}) end
 local state,bssid,cli_unavailable=sta_auth_status(iface)
 local result=bridge_status(iface,state=="COMPLETED",bssid)
 if not result.ready and not result.reason then
  result.reason=cli_unavailable and "wireless_supplicant_unavailable" or (state~="COMPLETED" and "wireless_association_pending" or nil)
 end
 if result.ready and req.verify_network then
  if not name(req.network) then fail("network") end
  local linked=optional("network.interface."..req.network,"status",{})
  if linked.up~=true then result.ready=false;result.reason="network_interface_pending" end
 end
 return observed(result)
end
__BRIDGE_TOGGLE__
__DELETE__
__RELOCATION__
__ORPHANS__
__SCAN__
local function run()
__CHECKED_ACTIONS__
 if req.action=="common_force_apply" then return common_force_apply() end
 if req.action=="common_applied" then return common_applied() end
 if req.action=="common_read" then return common_read() end
 if req.action=="common_stage" then return common_stage() end
 if req.action=="common_commit" then return common_commit() end
 if req.action=="move_preview" then return move_preview() end
 if req.action=="move_stage" then return move_stage() end
 if req.action=="move_status" then return move_status() end
 if req.action=="pending_review" then return pending_review() end
 if req.action=="pending_commit" then return pending_commit() end
 if req.action=="inspect" then return inspect(false) end
 if req.action=="scan_environment" then return inspect(true) end
 if req.action=="password" then
  if not name(req.section) then fail("changed") end
  local c=clean();local before=revision()
  if before~=req.revision then fail("changed") end
  local row=c:get_all("wireless",req.section)
  if not row or row[".type"]~="wifi-iface" or (row.mode~="sta" and row.mode~="ap") then fail("changed") end
  local key=type(row.key)=="string" and row.key or ""
  if #key>256 then fail("password") end
  clean();if before~=revision() then fail("changed") end
  return {password=key}
 end
 if req.action=="management_path" then return management_path() end
 if req.action=="session" then return session() end
 if req.action=="delete_stage" then return delete_stage() end
 if req.action=="delete_status" then return delete_status() end
 if req.action=="stage_toggle" then return stage_toggle() end
 if req.action=="toggle_status" then return toggle_status() end
 if req.action=="toggle_saved_status" then return toggle_saved_status() end
 if req.action=="stage" then return stage() end
 if req.action=="status" then return status() end
 if req.action=="saved_status" then return saved_status() end
 if req.action=="orphan_preview" then return orphan_preview() end
 if req.action=="orphan_cleanup" then return orphan_cleanup() end
 if req.action=="save_only_commit" then return save_session_commit(function() saved_status() end) end
 if req.action=="discard_session" then rpc("session","destroy",{ubus_rpc_session=sid()});return {discarded=true} end
 if req.action=="revision" then return {revision=revision(),dhcp_revision=dhcp_revision()} end
 if req.action=="runtime" then
  local rs=rpc("network.wireless","status",{})[req.radio] or {};local active={}
  for _,iface in ipairs(rs.interfaces or {}) do
   if rs.up==true and not rs.pending and optional("network.device","status",{name=iface.ifname}).up==true then active[#active+1]=iface.section end
  end
  return {active=active,pending=rs.pending==true,up=rs.up==true}
 end
 if req.action=="scan" then return scan_native() end
 if req.action=="finish" then
  local method=req.confirm and "confirm" or "rollback"
  local _,err=bus:call("uci",method,{ubus_rpc_session=sid()})
  if err and not (req.unapplied and err==5) then fail("recovery") end
  rpc("session","destroy",{ubus_rpc_session=sid()})
  return {finished=true}
 end
 fail("action")
end
local ok,result=pcall(run)
bus:close()
if ok then io.write(json.stringify({ok=true,result=result}))
else io.write(json.stringify({ok=false,code=type(result)=="table" and result.code or "internal",native_error=type(result)=="table" and result.native_error or nil,scan_interface=type(result)=="table" and result.scan_interface or nil,scan_target=type(result)=="table" and result.scan_target or nil,verification=type(result)=="table" and result.verification or nil,actual_type=type(result)=="table" and result.actual_type or nil,expected_type=type(result)=="table" and result.expected_type or nil})) end
'''

BOOT = BOOT.replace("__CHECKED_APPLY__", CHECKED_APPLY).replace("__CHECKED_ACTIONS__", CHECKED_ACTIONS).replace("__CAPABILITIES__", NETIFD_BOOL_LUA + CAPABILITIES_LUA).replace("__DEVICE_OPTIONS__", ",".join(json.dumps(k) for k in RADIO_SETTINGS)).replace("__INTERFACE_OPTIONS__", ",".join(json.dumps(k) for k in IFACE_SETTINGS)).replace("__SCAN__", SCAN).replace("__ORPHANS__", ORPHANS).replace("__RELOCATION__", RELOCATION).replace("__PENDING__", PENDING).replace("__WIRELESS_RUNTIME__", WIRELESS_RUNTIME + STA_AUTH_STATUS).replace("__SAVE_ONLY__", SAVE_ONLY).replace("__COMMON_SETTINGS__", COMMON_SETTINGS).replace("__IDENTITY__", IDENTITY).replace("__BRIDGE_HELPERS__", BRIDGE).replace("__BRIDGE_STATUS__", STATUS).replace("__BRIDGE_TOGGLE__", TOGGLE).replace("__DELETE__", DELETE).replace("__IFACE_KEYS__", ",".join(json.dumps(k) for k in IFACE_KEYS)).replace("__RADIO_KEYS__", ",".join(json.dumps(k) for k in RADIO_KEYS))

PROBE = TOOL_RUNTIME_SH + r'''
for key in uci ubus iw wpa_cli hostapd wpa_supplicant rpcd; do
 if command -v "$key" >/dev/null 2>&1; then printf '%s=1\n' "$key";else printf '%s=0\n' "$key";fi
done
for key in iw wpa_cli;do
 if rm_tool_runtime "$key";then printf '%s_runtime=1\n' "$key";else printf '%s_runtime=0\n' "$key";fi
done
for key in uci session iwinfo network.wireless;do
 if ubus list "$key" 2>/dev/null | grep -Fx "$key" >/dev/null 2>&1;then printf 'bus_%s=1\n' "$key";else printf 'bus_%s=0\n' "$key";fi
done
module=0;test -f /usr/lib/rpcd/iwinfo.so && module=1;printf 'iwinfo_module=%s\n' "$module"
for feature in sae acs 11ac 11ax 11be 11r eap owe;do
 if hostapd -v"$feature" >/dev/null 2>&1;then printf 'ap_%s=1\n' "$feature";else printf 'ap_%s=0\n' "$feature";fi
done
if wpa_supplicant -vowe >/dev/null 2>&1;then printf 'sta_owe=1\n';else printf 'sta_owe=0\n';fi
if wpa_supplicant -vsae >/dev/null 2>&1;then printf 'sta_sae=1\n';else printf 'sta_sae=0\n';fi
rpcmethods=$(ubus -v list uci 2>/dev/null)
rollback=1
for method in apply confirm rollback;do
 case "$rpcmethods" in *\"$method\"*) :;; *) rollback=0;; esac
done
printf 'rollback=%s\n' "$rollback"
if command -v relayd >/dev/null 2>&1 && test -x /etc/init.d/relayd;then printf 'relayd=1\n';else printf 'relayd=0\n';fi
'''

def wireless_command(action, lua_bin="lua", **values):
    """JSON 与 shell 双层隔离请求；长脚本由公共执行器经标准输入传输。"""
    if lua_bin not in _LUA_BINS:
        raise ValueError("不支持的 Lua 解释器。")
    import secrets
    values.setdefault("save_nonce", secrets.token_hex(16))
    payload = json.dumps(dict(action=action, **values), ensure_ascii=True)
    return lua_bin + " - " + quote_argument(payload) + " <<'WINBOX_WIRELESS_SETUP'\n" + BOOT + "\nWINBOX_WIRELESS_SETUP"
