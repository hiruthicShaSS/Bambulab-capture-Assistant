"""Builds the MacroDroid macro "Bambu Capture Assistant" from a MacroDroid backup (.mdr).

python phone/build_macro.py <backup.mdr> <out.mdr>

The output is the same backup with:
  * the new macro added (triggers capture / upload / delete / alert / status on MacroDroid's
    HTTP server)
  * the old "3D Printer Timelapse" macro disabled (it listens on /capture too)

Every request from the server carries its parameters in the query string, including
cb = the server URL, so nothing here hard-codes the server address.
"""
import copy
import json
import random
import sys

OPEN_CAMERA = "net.sourceforge.opencamera"
CAMERA_DIR = "/sdcard/DCIM/OpenCamera"
TAR_PATH = "/sdcard/Download/bambu_batch.tar"
MARK_PATH = "/sdcard/Download/.bambu_last_upload"

# MacroDroid variable types
T_INT, T_STRING, T_DICT = 1, 2, 4


def guid():
    return random.randint(-(2 ** 63), 2 ** 63 - 1)


def base(cls, **kw):
    d = {"disableLogging": False, "m_SIGUID": guid(), "m_classType": cls, "m_comment": "",
         "m_constraintList": [], "m_isDisabled": False, "m_isOrCondition": False}
    d.update(kw)
    return d


def var(name, vtype):
    return {"dictionary": {"entries": [], "isArray": False, "variableType": 4, "type": "Dictionary"},
            "isActionBlockWorkingVar": False, "isLocalVar": True, "isSecure": False,
            "m_booleanValue": False, "m_decimalValue": 0.0, "m_intValue": 0, "m_name": name,
            "m_stringValue": "", "m_type": vtype, "supportsInput": True, "supportsOutput": True}


def empty_keys():
    return {"keys": []}


def http_trigger(identifier):
    return base("HttpServerTrigger", identifier=identifier, ipAddressWhiteList=[], headerParams=[],
                queryParamsDictionaryName="q", queryParamsDictionaryKeys=empty_keys(),
                responseCode="OK", responseText="OK", sendResponse=True,
                saveBodyToFile=False, saveBodyToFileDirectory="", saveBodyToFileFilename="",
                saveBodyVariableName="", saveBodyDictionaryKeys=empty_keys(),
                variableWhiteList=[], variableWhiteListEnabled=False)


def if_trigger(trigger, phone_ip_port, extra_constraints=()):
    c = base("TriggerThatInvokedConstraint", m_not=False, m_siGuidThatInvoked=trigger["m_SIGUID"],
             m_triggerName=f"HTTP Server Request: http://{phone_ip_port}/{trigger['identifier']}")
    return base("IfConditionAction", childrenCollapsed=False, dontLogIfConditionIsFalse=True,
                m_constraintList=[c, *extra_constraints])


def else_():
    return base("ElseAction")


def end_if():
    return base("EndIfAction")


def pause(ms):
    return base("PauseAction", m_delayInMilliSeconds=ms, m_delayInSeconds=0, m_useAlarm=False,
                m_variable=None, unitForVariables=0, varDictionaryKeys=empty_keys())


def shell(script, out_var, timeout=60):
    return base("ShellScriptAction", blockNextAction=True, m_nonRoot=True, m_script=script,
                m_variableToSaveResponse=var(out_var, T_STRING), m_variableToSaveErrorResponse=None,
                timeoutSeconds=timeout, useHelper=False, useShizuku=False,
                varDictionaryKeys=empty_keys(), varErrorDictionaryKeys=empty_keys())


def http_request(url, method="GET", body_file=None, timeout=20, block=False):
    cfg = {
        "allFilesAccessPath": "", "allowAnyCertificate": False,
        "basicAuthEnabled": False, "basicAuthPassword": "", "basicAuthUsername": "",
        "blockNextAction": block, "clientCertEnabled": False, "clientCertKeyStoreDisplayName": "",
        "clientCertKeyStoreUri": "", "clientCertPassword": "",
        "contentBodyDynamicFileName": "", "contentBodyFileDisplayName": "", "contentBodyFileUri": "",
        "contentBodyFolderDisplayName": "", "contentBodyFolderUri": "",
        "contentBodySource": 1 if body_file else 0, "contentBodyText": "",
        "contentType": "application/x-tar" if body_file else "text/plain",
        "followRedirects": True, "headerParams": [], "localFileUri": f"file://{body_file}" if body_file else "",
        "maxTotalDurationSeconds": 3600, "prettifyJson": False, "proxyEnabled": False, "proxyHost": "",
        "proxyPort": 0, "proxyType": 0, "queryParams": [], "requestTimeOutSeconds": timeout,
        "requestType": 1 if method == "POST" else 0,
        "responseDictionaryKeys": empty_keys(), "responseVariableName": "",
        "returnCodeDictionaryKeys": empty_keys(), "returnCodeVariableName": "",
        "returnHeadersDictionaryKeys": empty_keys(), "returnHeadersVariableName": "",
        "saveResponseAllFilesAccessPath": "", "saveResponseFileName": "",
        "saveResponseFolderPathDisplayName": "", "saveResponseFolderPathUri": "",
        "saveResponseType": 0, "saveResponseUseAllFilesAccess": False,
        "saveReturnCodeToVariable": False, "saveReturnHeadersToVariable": False,
        "urlToOpen": url, "useAllFilesAccess": False,
        # Body = "File -> Local File URI" (needs MacroDroid's All files access). This is the
        # option that worked on the phone; "Static filename" needs a file picked by hand.
        "useLocalFileUri": bool(body_file), "useStaticContentBodyFile": False,
    }
    return base("HttpRequestAction", requestConfig=cfg)


def notification(subject, text):
    return base("NotificationAction", m_notificationSubject=subject, m_notificationText=text,
                m_overwriteExisting=True, m_priority=1, m_ringtoneIndex=0, m_ringtoneName="",
                m_runMacroWhenPressed=False, m_macroGUIDToRun=0, notificatonId=7301,
                notificationIdString="bambu", notificationChannelName="", m_notificationChannelType=0,
                iconType=0, m_imageResourceName="launcher_no_border",
                m_imagePackageName="com.arlosoft.macrodroid", m_imageResourceId=0, m_imageUri="",
                notificationActionButtons=[], disableHtml=False, maintainSpaces=False,
                persistentNotification=False, liveNotification=False, autoExpand=True,
                displayOverStatusBar=False, preventRemovalByBin=False, reshowIfDismissed=False,
                showAsOverlayOption=0, yPosition=0.0, m_textColor=-1, m_backgroundColor=-14606047,
                m_iconBgColor=0, iconText="", group="", conversationStyle=False, dimBackground=False,
                preventAndroid16Grouping=False, preventBackButtonClosing=False, blockNextAction=False,
                shortCriticalText="", configuredActionClassType="", configuredActionJson="",
                configuredActionName="", macroNameToRun="", overlayOptionBooleanVariableName="",
                overlayOptionBooleanDictionaryKeys=empty_keys())


def toast(text):
    return base("ToastAction", cancelPrevious=False, cancelPreviousThisMacroOnly=False, disableHtml=False,
                m_backgroundColor=-14606047, m_displayIcon=False, m_duration=0, m_horizontalPosition=0,
                m_imageName="launcher_no_border", m_imagePackageName="com.arlosoft.macrodroid",
                m_imageResourceName="launcher_no_border", m_messageText=text, m_position=0,
                m_textColor=-1, m_tintIcon=False, maintainSpaces=False, textAlignment=0,
                textAlignmentRelative=True, useTextOnly=True)


Q = "{lv=q[%s]}"

ACK_SCRIPT = f"ls -t {CAMERA_DIR}/IMG_*.jpg 2>/dev/null | head -n 1 | xargs basename"

UPLOAD_SCRIPT = f"""cd {CAMERA_DIR} || exit 1
F="{Q % 'files'}"
case "$F" in *lv=*) F="";; esac
if [ -n "$F" ]; then
  LIST=$(echo "$F" | tr ',' ' ')
elif [ -f {MARK_PATH} ]; then
  LIST=$(find . -maxdepth 1 -name 'IMG_*.jpg' -newer {MARK_PATH} | sed 's#^./##')
else
  LIST=""
fi
rm -f {TAR_PATH}
touch {MARK_PATH}
OK=""
for f in $LIST; do [ -f "$f" ] && OK="$OK $f"; done
if [ -n "$OK" ]; then tar cf {TAR_PATH} $OK && echo packed$(echo $OK | wc -w); else tar cf {TAR_PATH} -T /dev/null; echo empty; fi"""

DELETE_SCRIPT = f"""cd {CAMERA_DIR} || exit 1
D=0; L=0
for f in $(echo "{Q % 'files'}" | tr ',' ' '); do
  case "$f" in IMG_*.jpg|IMG_*.jpeg) ;; *) continue;; esac
  if [ -f "$f" ]; then rm -f "$f"; if [ -f "$f" ]; then L=$((L+1)); else D=$((D+1)); fi; fi
done
rm -f {TAR_PATH}
echo "$D $L\""""


# Phone health for the dashboard. Non-root shell: sysfs values may be blocked by SELinux on some
# phones, so the request also carries MacroDroid's own magic text for battery and power, and the
# server takes whichever arrived. Output is a query string.
STATUS_SCRIPT = f"""B=/sys/class/power_supply/battery
cap=$(cat $B/capacity 2>/dev/null); st=$(cat $B/status 2>/dev/null | tr ' ' '_'); bt=$(cat $B/temp 2>/dev/null)
ct=0
for z in /sys/class/thermal/thermal_zone*/temp; do
  t=$(cat "$z" 2>/dev/null) || continue
  case "$t" in ''|*[!0-9]*) continue;; esac
  [ "$t" -gt "$ct" ] && [ "$t" -lt 130000 ] && ct=$t
done
set -- $(df -k /sdcard 2>/dev/null | tail -n 1)
n=$(ls {CAMERA_DIR} 2>/dev/null | grep -c '^IMG_')
up=$(cut -d' ' -f1 /proc/uptime 2>/dev/null)
echo "bat=$cap&st=$st&bt=$bt&ct=$ct&tot=$2&free=$4&n=$n&up=$up"
"""


def build_macro(phone_ip_port, old_macro):
    # Keep the old macro's "Open Camera in front" check, but only for captures.
    cam_constraints = [copy.deepcopy(c) for c in old_macro["m_constraintList"]
                       if not c.get("m_isDisabled") and c["m_classType"] == "ActiveApplicationConstraint"]
    for c in cam_constraints:
        c["m_SIGUID"] = guid()
    shutter = next(copy.deepcopy(a) for a in old_macro["m_actionList"]
                   if a["m_classType"] == "UIInteractionAction" and not a.get("m_isDisabled")
                   and OPEN_CAMERA in json.dumps(a))
    shutter["m_SIGUID"] = guid()

    t_cap, t_up, t_del, t_alert, t_stat = (http_trigger(n) for n in
                                          ("capture", "upload", "delete", "alert", "status"))
    status_url = (f"{Q % 'cb'}/api/phone/status?{{lv=out}}"
                  "&mbat=[battery]&mbt=[battery_temp]&mpow=[power]&front=")
    cb = Q % "cb"
    actions = [
        if_trigger(t_cap, phone_ip_port, cam_constraints),
        shutter,
        pause(2000),
        shell(ACK_SCRIPT, "out", timeout=15),
        http_request(f"{cb}/api/phone/ack?layer={Q % 'layer'}&job={Q % 'job'}&sample={Q % 'sample'}"
                     f"&file={{lv=out}}", timeout=10),
        end_if(),

        if_trigger(t_up, phone_ip_port),
        shell(UPLOAD_SCRIPT, "out", timeout=120),
        http_request(f"{cb}/api/phone/batch?job={Q % 'job'}&batch={Q % 'batch'}", method="POST",
                     body_file=TAR_PATH, timeout=180, block=True),
        end_if(),

        if_trigger(t_del, phone_ip_port),
        shell(DELETE_SCRIPT, "out", timeout=120),
        http_request(f"{cb}/api/phone/deleted?job={Q % 'job'}&batch={Q % 'batch'}&result={{lv=out}}",
                     timeout=10),
        end_if(),

        if_trigger(t_alert, phone_ip_port),
        notification("3D print alert", Q % "msg"),
        end_if(),

        if_trigger(t_stat, phone_ip_port),
        shell(STATUS_SCRIPT, "out", timeout=15),
        base("IfConditionAction", childrenCollapsed=False, dontLogIfConditionIsFalse=True,
             m_constraintList=[{**copy.deepcopy(c), "m_SIGUID": guid()} for c in cam_constraints]),
        http_request(status_url + "1", timeout=10),
        else_(),
        http_request(status_url + "0", timeout=10),
        end_if(),
        end_if(),
    ]
    macro = copy.deepcopy(old_macro)
    macro.update({
        "m_GUID": guid(), "m_name": "Bambu Capture Assistant",
        "m_description": "Driven by the bambulab-capture-assistant server: capture, upload, delete, alert, status.",
        "m_enabled": True, "m_triggerList": [t_cap, t_up, t_del, t_alert, t_stat], "m_actionList": actions,
        "m_constraintList": [], "localVariables": [var("q", T_DICT), var("out", T_STRING)],
        "lastEditedTimestamp": 0,
    })
    return macro


def main(src, dst):
    backup = json.load(open(src, encoding="utf-8"))
    macros = backup["macroList"]
    old = next(m for m in macros if m["m_name"] == "3D Printer Timelapse")
    phone = old["m_actionList"][0]["m_constraintList"][0]["m_triggerName"].split("//")[1].split("/")[0]
    new = build_macro(phone, old)
    old["m_enabled"] = False
    backup["macroList"] = [m for m in macros if m["m_name"] != new["m_name"]] + [new]
    json.dump(backup, open(dst, "w", encoding="utf-8"))
    print(f"wrote {dst}: {len(backup['macroList'])} macros, phone {phone}")


if __name__ == "__main__":
    main(*sys.argv[1:3])
