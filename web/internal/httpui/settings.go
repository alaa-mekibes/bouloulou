package httpui

import (
	"context"
	"fmt"
	"net/http"
	"regexp"
	"strconv"
	"strings"
	"time"
)

var settingsToken = regexp.MustCompile(`^[0-9a-f]{64}$`)
var releaseVersion = regexp.MustCompile(`^v[0-9]+\.[0-9]+\.[0-9]+$`)

type settingsValues struct {
	Motd               string `json:"motd"`
	MaxPlayers         int    `json:"max-players"`
	Difficulty         string `json:"difficulty"`
	Gamemode           string `json:"gamemode"`
	Pvp                bool   `json:"pvp"`
	SpawnProtection    int    `json:"spawn-protection"`
	AllowNether        bool   `json:"allow-nether"`
	EnableCommandBlock bool   `json:"enable-command-block"`
	ForceGamemode      bool   `json:"force-gamemode"`
	ViewDistance       int    `json:"view-distance"`
	SimulationDistance int    `json:"simulation-distance"`
}

type settingChange struct {
	Key string
	Old string
	New string
}

type settingsView struct {
	Values          settingsValues
	Version         string
	Available       bool
	Error           string
	Preview         []settingChange
	PreviewReady    bool
	RestartRequired bool
	Notice          string
	Installed       string
	UpdateStatus    string
	Latest          string
	ReleaseNotice   string
	ReleaseError    string
}

var settingsKinds = map[string]string{
	"motd": "string", "max-players": "int", "difficulty": "string", "gamemode": "string",
	"pvp": "bool", "spawn-protection": "int", "allow-nether": "bool",
	"enable-command-block": "bool", "force-gamemode": "bool", "view-distance": "int",
	"simulation-distance": "int",
}

func formatSettingValue(value any) (string, bool) {
	switch v := value.(type) {
	case string:
		return v, len(v) <= 200
	case bool:
		return strconv.FormatBool(v), true
	case float64:
		if v != float64(int(v)) || v < -100000 || v > 100000 {
			return "", false
		}
		return strconv.Itoa(int(v)), true
	default:
		return "", false
	}
}

func parseBrokerSettings(raw any) (settingsValues, error) {
	var values settingsValues
	object, ok := raw.(map[string]any)
	if !ok || len(object) != len(settingsKinds) {
		return values, fmt.Errorf("invalid settings object")
	}
	for key := range settingsKinds {
		if _, present := object[key]; !present {
			return values, fmt.Errorf("missing setting %s", key)
		}
	}
	motd, ok := object["motd"].(string)
	if !ok || len(motd) < 1 || len(motd) > 200 || strings.TrimSpace(motd) != motd ||
		strings.ContainsAny(motd, "\r\n\t") {
		return values, fmt.Errorf("invalid motd")
	}
	values.Motd = motd
	ints := map[string]*int{
		"max-players": &values.MaxPlayers, "spawn-protection": &values.SpawnProtection,
		"view-distance": &values.ViewDistance, "simulation-distance": &values.SimulationDistance,
	}
	for key, target := range ints {
		number, ok := object[key].(float64)
		if !ok || number != float64(int(number)) || number < -1000 || number > 100000 {
			return values, fmt.Errorf("invalid %s", key)
		}
		*target = int(number)
	}
	if values.MaxPlayers < 1 || values.MaxPlayers > 1000 ||
		values.SpawnProtection < 0 || values.SpawnProtection > 100 ||
		values.ViewDistance < 3 || values.ViewDistance > 32 ||
		values.SimulationDistance < 3 || values.SimulationDistance > 32 {
		return values, fmt.Errorf("setting out of range")
	}
	difficulty, ok := object["difficulty"].(string)
	if !ok || (difficulty != "peaceful" && difficulty != "easy" && difficulty != "normal" && difficulty != "hard") {
		return values, fmt.Errorf("invalid difficulty")
	}
	values.Difficulty = difficulty
	gamemode, ok := object["gamemode"].(string)
	if !ok || (gamemode != "survival" && gamemode != "creative" && gamemode != "adventure" && gamemode != "spectator") {
		return values, fmt.Errorf("invalid gamemode")
	}
	values.Gamemode = gamemode
	bools := map[string]*bool{
		"pvp": &values.Pvp, "allow-nether": &values.AllowNether,
		"enable-command-block": &values.EnableCommandBlock, "force-gamemode": &values.ForceGamemode,
	}
	for key, target := range bools {
		value, ok := object[key].(bool)
		if !ok {
			return values, fmt.Errorf("invalid %s", key)
		}
		*target = value
	}
	return values, nil
}

func (v settingsValues) toMap() map[string]any {
	return map[string]any{
		"motd": v.Motd, "max-players": v.MaxPlayers, "difficulty": v.Difficulty,
		"gamemode": v.Gamemode, "pvp": v.Pvp, "spawn-protection": v.SpawnProtection,
		"allow-nether": v.AllowNether, "enable-command-block": v.EnableCommandBlock,
		"force-gamemode": v.ForceGamemode, "view-distance": v.ViewDistance,
		"simulation-distance": v.SimulationDistance,
	}
}

func parseSettingsForm(r *http.Request) (settingsValues, error) {
	var values settingsValues
	if len(r.PostForm["motd"]) != 1 || len(r.PostForm["difficulty"]) != 1 ||
		len(r.PostForm["gamemode"]) != 1 {
		return values, fmt.Errorf("missing setting")
	}
	values.Motd = r.PostForm.Get("motd")
	values.Difficulty = r.PostForm.Get("difficulty")
	values.Gamemode = r.PostForm.Get("gamemode")
	ints := map[string]*int{
		"max-players": &values.MaxPlayers, "spawn-protection": &values.SpawnProtection,
		"view-distance": &values.ViewDistance, "simulation-distance": &values.SimulationDistance,
	}
	for key, target := range ints {
		if len(r.PostForm[key]) != 1 {
			return values, fmt.Errorf("missing %s", key)
		}
		raw := r.PostForm.Get(key)
		number, err := strconv.Atoi(raw)
		if err != nil {
			return values, fmt.Errorf("invalid %s", key)
		}
		*target = number
	}
	bools := map[string]*bool{
		"pvp": &values.Pvp, "allow-nether": &values.AllowNether,
		"enable-command-block": &values.EnableCommandBlock, "force-gamemode": &values.ForceGamemode,
	}
	for key, target := range bools {
		valuesList := r.PostForm[key]
		if len(valuesList) == 0 {
			*target = false
			continue
		}
		if len(valuesList) != 1 || valuesList[0] != "true" {
			return values, fmt.Errorf("invalid %s", key)
		}
		*target = true
	}
	if _, err := parseBrokerSettings(map[string]any{
		"motd": values.Motd, "max-players": float64(values.MaxPlayers),
		"difficulty": values.Difficulty, "gamemode": values.Gamemode,
		"pvp": values.Pvp, "spawn-protection": float64(values.SpawnProtection),
		"allow-nether": values.AllowNether, "enable-command-block": values.EnableCommandBlock,
		"force-gamemode": values.ForceGamemode, "view-distance": float64(values.ViewDistance),
		"simulation-distance": float64(values.SimulationDistance),
	}); err != nil {
		return values, err
	}
	return values, nil
}

func parseSettingChanges(raw any) ([]settingChange, bool, error) {
	list, ok := raw.([]any)
	if !ok || len(list) > len(settingsKinds) {
		return nil, false, fmt.Errorf("invalid changes")
	}
	changes := make([]settingChange, 0, len(list))
	seen := make(map[string]bool)
	for _, item := range list {
		entry, ok := item.(map[string]any)
		if !ok || len(entry) != 3 {
			return nil, false, fmt.Errorf("invalid change")
		}
		key, ok := entry["key"].(string)
		if !ok || settingsKinds[key] == "" || seen[key] {
			return nil, false, fmt.Errorf("invalid change key")
		}
		oldValue, oldOK := formatSettingValue(entry["old"])
		newValue, newOK := formatSettingValue(entry["new"])
		if !oldOK || !newOK {
			return nil, false, fmt.Errorf("invalid change value")
		}
		seen[key] = true
		changes = append(changes, settingChange{Key: key, Old: oldValue, New: newValue})
	}
	return changes, len(changes) > 0, nil
}

func (h *Handler) fetchRelease(r *http.Request) (installed, status, latest, message string) {
	ctx, cancel := context.WithTimeout(r.Context(), 25*time.Second)
	defer cancel()
	installed = "unknown"
	response, err := h.broker.CallV5(ctx, "bouloulou.version", nil)
	if err != nil {
		message = "The installed version is unavailable."
	} else if !response.OK {
		message = brokerErrorInfo(response).message
	} else if value, ok := response.Result["version"].(string); !ok ||
		(value != "unknown" && !releaseVersion.MatchString(value)) {
		message = "The installed version is unavailable."
	} else {
		installed = value
	}
	status = "unknown"
	update, err := h.broker.CallV5(ctx, "bouloulou.update_availability", nil)
	if err != nil {
		message = "Update availability is unknown."
		return
	}
	if !update.OK {
		message = brokerErrorInfo(update).message
		return
	}
	if value, ok := update.Result["status"].(string); ok &&
		(value == "available" || value == "current" || value == "unknown") {
		status = value
	} else {
		message = "Update availability is unknown."
		return
	}
	if value, ok := update.Result["latest"].(string); ok && releaseVersion.MatchString(value) {
		latest = value
	}
	if status == "available" && latest == "" {
		status = "unknown"
		message = "Update availability is unknown."
	}
	return
}

func (h *Handler) renderSettings(w http.ResponseWriter, r *http.Request, csrf string, status int,
	proposed *settingsValues, preview []settingChange, version, notice string) {
	data := &pageData{Page: "settings", Title: "Settings", Theme: themeFromRequest(r), CSRF: csrf}
	view := settingsView{Installed: "unknown", UpdateStatus: "unknown", Notice: notice}
	installed, update, latest, releaseMessage := h.fetchRelease(r)
	view.Installed, view.UpdateStatus, view.Latest, view.ReleaseError = installed, update, latest, releaseMessage
	ctx, cancel := context.WithTimeout(r.Context(), 20*time.Second)
	defer cancel()
	response, err := h.broker.CallV5(ctx, "server.settings_get", nil)
	if err != nil {
		view.Error = describeTransportError(err)
	} else if !response.OK {
		failure := brokerErrorInfo(response)
		if failure.code == "unavailable" || failure.code == "not_installed" {
			view.Error = "Start the server once before editing its settings."
		} else {
			view.Error = failure.message
		}
	} else {
		values, parseErr := parseBrokerSettings(response.Result["settings"])
		versionValue, versionOK := response.Result["version"].(string)
		if parseErr != nil || !versionOK || !settingsToken.MatchString(versionValue) {
			view.Error = "The server settings are unavailable or malformed."
		} else {
			view.Available, view.Values, view.Version = true, values, versionValue
		}
	}
	if proposed != nil && view.Available {
		view.Values = *proposed
		if version != "" {
			view.Version = version
		}
		view.Preview, view.PreviewReady = preview, true
		view.RestartRequired = len(preview) > 0
	}
	data.Settings = view
	h.render(w, r, status, "settings-page", data)
}

func (h *Handler) handleSettingsGet(w http.ResponseWriter, r *http.Request) {
	_, csrf, ok := h.requireAuth(w, r)
	if ok {
		h.renderSettings(w, r, csrf, http.StatusOK, nil, nil, "", "")
	}
}

func (h *Handler) settingsPostForm(w http.ResponseWriter, r *http.Request) (string, settingsValues, string, bool) {
	_, csrf, ok := h.requireAuth(w, r)
	if !ok {
		return "", settingsValues{}, "", false
	}
	if !h.parseForm(w, r, maxSmallBody) {
		h.renderError(w, r, http.StatusBadRequest, "Invalid request", "The settings request could not be read.")
		return "", settingsValues{}, "", false
	}
	if !h.checkOrigin(r) || !h.checkCSRF(r, csrf) {
		h.renderError(w, r, http.StatusForbidden, "Request rejected", "The request origin or security token is invalid.")
		return "", settingsValues{}, "", false
	}
	values, err := parseSettingsForm(r)
	if err != nil {
		h.renderError(w, r, http.StatusBadRequest, "Invalid settings", "Check the selected server settings and try again.")
		return "", settingsValues{}, "", false
	}
	if len(r.PostForm["version"]) != 1 || !settingsToken.MatchString(r.PostForm.Get("version")) {
		h.renderError(w, r, http.StatusBadRequest, "Invalid settings", "Reload the page before changing settings.")
		return "", settingsValues{}, "", false
	}
	return csrf, values, r.PostForm.Get("version"), true
}

func settingsErrorStatus(failure brokerFailure) int {
	switch failure.code {
	case "bad_request", "invalid_config":
		return http.StatusBadRequest
	case "conflict", "busy":
		return http.StatusConflict
	default:
		return http.StatusBadGateway
	}
}

func (h *Handler) handleSettingsValidate(w http.ResponseWriter, r *http.Request) {
	csrf, values, version, ok := h.settingsPostForm(w, r)
	if !ok {
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 20*time.Second)
	defer cancel()
	response, err := h.broker.CallV5(ctx, "server.settings_validate", map[string]any{
		"settings": values.toMap(), "version": version,
	})
	if err != nil {
		h.renderError(w, r, http.StatusBadGateway, "Preview failed", describeTransportError(err))
		return
	}
	if !response.OK {
		failure := brokerErrorInfo(response)
		h.renderError(w, r, settingsErrorStatus(failure), "Preview failed", failure.message)
		return
	}
	changes, hasChanges, parseErr := parseSettingChanges(response.Result["changes"])
	resultVersion, versionOK := response.Result["version"].(string)
	restart, restartOK := response.Result["restart_required"].(bool)
	if parseErr != nil || !versionOK || !settingsToken.MatchString(resultVersion) ||
		!restartOK || restart != hasChanges {
		h.renderError(w, r, http.StatusBadGateway, "Preview failed", "The broker returned an invalid settings preview.")
		return
	}
	notice := "No changes to apply."
	if hasChanges {
		notice = "Review the changes, then apply them."
	}
	h.renderSettings(w, r, csrf, http.StatusOK, &values, changes, resultVersion, notice)
}

func (h *Handler) handleSettingsApply(w http.ResponseWriter, r *http.Request) {
	csrf, values, version, ok := h.settingsPostForm(w, r)
	if !ok {
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 30*time.Second)
	defer cancel()
	response, err := h.broker.CallV5(ctx, "server.settings_apply", map[string]any{
		"settings": values.toMap(), "version": version,
	})
	if err != nil {
		h.renderError(w, r, http.StatusBadGateway, "Apply failed", describeTransportError(err))
		return
	}
	if !response.OK {
		failure := brokerErrorInfo(response)
		h.renderError(w, r, settingsErrorStatus(failure), "Apply failed", failure.message)
		return
	}
	_, hasChanges, parseErr := parseSettingChanges(response.Result["changes"])
	_, versionOK := response.Result["version"].(string)
	restart, restartOK := response.Result["restart_required"].(bool)
	if parseErr != nil || !versionOK || !restartOK || restart != hasChanges {
		h.renderError(w, r, http.StatusBadGateway, "Apply failed", "The broker returned an invalid settings result.")
		return
	}
	notice := "No changes were applied."
	if hasChanges {
		notice = "Settings applied. Restart the Minecraft server to use the new settings."
	}
	h.renderSettings(w, r, csrf, http.StatusOK, nil, nil, "", notice)
}
