"""Compare netifd's loaded wireless configuration before declaring readiness."""
WIRELESS_RUNTIME = r'''
local function runtime_scalar(value)
 if value==true then return "1" end
 if value==false then return "0" end
 return value~=nil and tostring(value) or nil
end
local function wireless_loaded(c,rs,section)
 local row=nil
 for _,iface in ipairs(rs.interfaces or {}) do if iface.section==section then row=iface;break end end
 if not row or type(row.config)~="table" or type(rs.config)~="table" then return false end
 for _,key in ipairs({"mode","ssid","encryption","key","macaddr"}) do
  local expected=c:get("wireless",section,key)
  if expected~=nil and runtime_scalar(row.config[key])~=runtime_scalar(expected) then return false,"wireless_config_"..key end
 end
 local radio=c:get("wireless",section,"device")
 for _,key in ipairs({"channel","htmode","country","txpower"}) do
  local expected=c:get("wireless",radio,key)
  if expected~=nil and runtime_scalar(rs.config[key])~=runtime_scalar(expected) then return false,"wireless_config_"..key end
 end
 return true
end
'''

STA_AUTH_STATUS = r'''
local function sta_auth_status(iface)
 local bss=optional("wpa_supplicant","bss_info",{iface=iface})
 local state=type(bss.wpa_state)=="string" and bss.wpa_state~="" and bss.wpa_state or nil
 local bssid=type(bss.bssid)=="string" and bss.bssid~="" and bss.bssid or nil
 if state then return state,bssid,false end
 local text=read("wpa_cli -i "..q(iface).." status")
 state=text:match("\nwpa_state=([^\r\n]+)") or text:match("^wpa_state=([^\r\n]+)")
 bssid=text:match("\nbssid=([^\r\n]+)") or text:match("^bssid=([^\r\n]+)")
 return state,bssid,state==nil
end
'''
