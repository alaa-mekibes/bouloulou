package httpui

import (
	"context"
	"fmt"
	"net/http"
	"regexp"
	"time"
)

var backupName = regexp.MustCompile(`^minecraft_[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{2}-[0-9]{2}(?:-[0-9]{2})?$`)
var restoreToken = regexp.MustCompile(`^[A-Za-z0-9_-]{20,128}$`)

var (
	backupTimeout          = 30 * time.Minute
	restoreValidateTimeout = 30 * time.Minute
)

var scheduleLabels = map[string]string{
	"daily": "Daily at 07:00", "weekly": "Weekly on Sunday at 07:00",
	"monthly": "Monthly on day 1 at 07:00", "disabled": "Disabled", "custom": "Custom",
}

type backupEntry struct {
	ID   string
	Size string
}

type restoreConfirmation struct {
	ID    string
	Token string
}

func backupSize(bytes float64) string {
	if bytes >= 1024*1024*1024 {
		return fmt.Sprintf("%.1f GiB", bytes/(1024*1024*1024))
	}
	if bytes >= 1024*1024 {
		return fmt.Sprintf("%.1f MiB", bytes/(1024*1024))
	}
	if bytes >= 1024 {
		return fmt.Sprintf("%.0f KiB", bytes/1024)
	}
	return fmt.Sprintf("%.0f bytes", bytes)
}

func (h *Handler) backupsPage(w http.ResponseWriter, r *http.Request, csrf string, status int, notice, warning string, restore *restoreConfirmation) {
	data := &pageData{
		Page: "backups", Title: "Backups", Theme: themeFromRequest(r),
		CSRF: csrf, BackupNotice: notice, BackupWarning: warning, RestoreConfirm: restore,
	}
	ctx, cancel := context.WithTimeout(r.Context(), 20*time.Second)
	defer cancel()
	list, err := h.broker.CallV3(ctx, "backup.list", nil)
	if err != nil {
		data.BackupError = describeTransportError(err)
	} else if !list.OK {
		data.BackupError = brokerErrorInfo(list).message
	} else if entries, ok := list.Result["backups"].([]any); !ok || len(entries) > 500 {
		data.BackupError = "The backup inventory is unavailable."
	} else {
		for _, raw := range entries {
			entry, ok := raw.(map[string]any)
			if !ok {
				data.BackupError = "The backup inventory is unavailable."
				break
			}
			id, named := entry["id"].(string)
			size, sized := entry["size_bytes"].(float64)
			if !named || !backupName.MatchString(id) || !sized || size <= 0 || size > 1e15 {
				data.BackupError = "The backup inventory is unavailable."
				break
			}
			data.Backups = append(data.Backups, backupEntry{id, backupSize(size)})
		}
		if data.BackupError != "" {
			data.Backups = nil
		}
	}
	schedule, err := h.broker.CallV3(ctx, "backup.schedule_get", nil)
	if err != nil {
		data.ScheduleError = describeTransportError(err)
	} else if !schedule.OK {
		data.ScheduleError = brokerErrorInfo(schedule).message
	} else if value, ok := schedule.Result["schedule"].(string); !ok || scheduleLabels[value] == "" {
		data.ScheduleError = "The backup schedule is unavailable."
	} else {
		data.Schedule = value
	}
	h.render(w, r, status, "backups-page", data)
}

func (h *Handler) handleBackupsGet(w http.ResponseWriter, r *http.Request) {
	_, csrf, ok := h.requireAuth(w, r)
	if ok {
		h.backupsPage(w, r, csrf, http.StatusOK, "", "", nil)
	}
}

func (h *Handler) verifyBackupForm(w http.ResponseWriter, r *http.Request, csrf string) bool {
	if !h.parseForm(w, r, maxSmallBody) {
		h.renderError(w, r, http.StatusBadRequest, "Invalid request", "The backup request could not be read.")
		return false
	}
	if !h.checkOrigin(r) || !h.checkCSRF(r, csrf) {
		h.renderError(w, r, http.StatusForbidden, "Request rejected", "The request origin or security token is invalid.")
		return false
	}
	return true
}

func (h *Handler) handleSchedulePost(w http.ResponseWriter, r *http.Request) {
	_, csrf, ok := h.requireAuth(w, r)
	if !ok {
		return
	}
	if !h.verifyBackupForm(w, r, csrf) {
		return
	}
	selected := r.PostForm.Get("schedule")
	if len(r.PostForm["schedule"]) != 1 || (selected != "daily" && selected != "weekly" && selected != "monthly" && selected != "disabled") {
		h.renderError(w, r, http.StatusBadRequest, "Invalid schedule", "Choose a supported backup schedule.")
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 20*time.Second)
	defer cancel()
	response, err := h.broker.CallV3(ctx, "backup.schedule_set", map[string]any{"schedule": selected})
	if err != nil {
		h.renderError(w, r, http.StatusBadGateway, "Schedule failed", describeTransportError(err))
		return
	}
	if !response.OK {
		h.renderError(w, r, http.StatusBadGateway, "Schedule failed", brokerErrorInfo(response).message)
		return
	}
	if response.Result["schedule"] != selected {
		h.renderError(w, r, http.StatusBadGateway, "Schedule failed", "The broker returned an invalid schedule.")
		return
	}
	h.backupsPage(w, r, csrf, http.StatusOK, "Schedule saved.", "", nil)
}

func (h *Handler) handleBackupCreate(w http.ResponseWriter, r *http.Request) {
	_, csrf, ok := h.requireAuth(w, r)
	if !ok {
		return
	}
	if !h.verifyBackupForm(w, r, csrf) {
		return
	}
	if r.PostForm.Get("confirm") != "yes" || len(r.PostForm["confirm"]) != 1 {
		h.renderError(w, r, http.StatusBadRequest, "Confirmation required", "Confirm that Minecraft will pause while the backup runs.")
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), backupTimeout)
	defer cancel()
	response, err := h.broker.CallV3(ctx, "backup.create", map[string]any{})
	if err != nil {
		h.renderError(w, r, http.StatusBadGateway, "Backup failed", describeTransportError(err))
		return
	}
	if !response.OK {
		failure := brokerErrorInfo(response)
		status := http.StatusBadGateway
		if failure.code == "busy" || failure.code == "timeout" {
			status = http.StatusConflict
		}
		h.renderError(w, r, status, "Backup failed", failure.message)
		return
	}
	created, valid := response.Result["created"].(string)
	if !valid || !backupName.MatchString(created) {
		h.renderError(w, r, http.StatusBadGateway, "Backup failed", "The broker returned an invalid backup identity.")
		return
	}
	warning := ""
	if raw, present := response.Result["warning"]; present {
		value, ok := raw.(string)
		if !ok || len(value) > 500 {
			h.renderError(w, r, http.StatusBadGateway, "Backup failed", "The broker returned an invalid backup response.")
			return
		}
		warning = value
	}
	h.backupsPage(w, r, csrf, http.StatusOK, "Backup created: "+created, warning, nil)
}

func (h *Handler) handleRestoreValidate(w http.ResponseWriter, r *http.Request) {
	_, csrf, ok := h.requireAuth(w, r)
	if !ok {
		return
	}
	if !h.verifyBackupForm(w, r, csrf) {
		return
	}
	id := r.PostForm.Get("id")
	if len(r.PostForm["id"]) != 1 || !backupName.MatchString(id) {
		h.renderError(w, r, http.StatusBadRequest, "Invalid backup", "Choose one supported backup to validate.")
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), restoreValidateTimeout)
	defer cancel()
	response, err := h.broker.CallV3(ctx, "backup.restore_validate", map[string]any{"id": id})
	if err != nil {
		h.renderError(w, r, http.StatusBadGateway, "Validation failed", describeTransportError(err))
		return
	}
	if !response.OK {
		failure := brokerErrorInfo(response)
		status := http.StatusBadGateway
		if failure.code == "busy" || failure.code == "timeout" {
			status = http.StatusConflict
		}
		h.renderError(w, r, status, "Validation failed", failure.message)
		return
	}
	returnedID, idOK := response.Result["id"].(string)
	token, tokenOK := response.Result["token"].(string)
	if !idOK || returnedID != id || !tokenOK || !restoreToken.MatchString(token) {
		h.renderError(w, r, http.StatusBadGateway, "Validation failed", "The broker returned an invalid restore confirmation.")
		return
	}
	h.backupsPage(w, r, csrf, http.StatusOK, "", "", &restoreConfirmation{ID: id, Token: token})
}

func (h *Handler) handleRestorePost(w http.ResponseWriter, r *http.Request) {
	_, csrf, ok := h.requireAuth(w, r)
	if !ok {
		return
	}
	if !h.verifyBackupForm(w, r, csrf) {
		return
	}
	id, token := r.PostForm.Get("id"), r.PostForm.Get("token")
	if len(r.PostForm["id"]) != 1 || !backupName.MatchString(id) ||
		len(r.PostForm["token"]) != 1 || !restoreToken.MatchString(token) {
		h.renderError(w, r, http.StatusBadRequest, "Invalid restore", "Validate a supported backup before restoring it.")
		return
	}
	if r.PostForm.Get("confirm") != "yes" || len(r.PostForm["confirm"]) != 1 {
		h.renderError(w, r, http.StatusBadRequest, "Confirmation required", "Confirm that the current world will be replaced by this backup.")
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), backupTimeout)
	defer cancel()
	response, err := h.broker.CallV3(ctx, "backup.restore", map[string]any{"id": id, "token": token})
	if err != nil {
		h.renderError(w, r, http.StatusBadGateway, "Restore failed", describeTransportError(err))
		return
	}
	if !response.OK {
		failure := brokerErrorInfo(response)
		status := http.StatusBadGateway
		if failure.code == "busy" || failure.code == "timeout" {
			status = http.StatusConflict
		}
		h.renderError(w, r, status, "Restore failed", failure.message)
		return
	}
	restored, valid := response.Result["restored"].(string)
	if !valid || restored != id {
		h.renderError(w, r, http.StatusBadGateway, "Restore failed", "The broker returned an invalid restore response.")
		return
	}
	h.backupsPage(w, r, csrf, http.StatusOK, "Backup restored: "+id, "", nil)
}

func (h *Handler) handleBackupDelete(w http.ResponseWriter, r *http.Request) {
	_, csrf, ok := h.requireAuth(w, r)
	if !ok {
		return
	}
	if !h.verifyBackupForm(w, r, csrf) {
		return
	}
	id := r.PostForm.Get("id")
	if len(r.PostForm["id"]) != 1 || !backupName.MatchString(id) {
		h.renderError(w, r, http.StatusBadRequest, "Invalid backup", "Choose one supported backup to delete.")
		return
	}
	if r.PostForm.Get("confirm") != "yes" || len(r.PostForm["confirm"]) != 1 {
		h.renderError(w, r, http.StatusBadRequest, "Confirmation required", "Confirm that the selected backup will be permanently deleted.")
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 30*time.Second)
	defer cancel()
	response, err := h.broker.CallV3(ctx, "backup.delete", map[string]any{"id": id})
	if err != nil {
		h.renderError(w, r, http.StatusBadGateway, "Delete failed", describeTransportError(err))
		return
	}
	if !response.OK {
		failure := brokerErrorInfo(response)
		status := http.StatusBadGateway
		if failure.code == "busy" {
			status = http.StatusConflict
		}
		h.renderError(w, r, status, "Delete failed", failure.message)
		return
	}
	deleted, valid := response.Result["deleted"].(string)
	if !valid || deleted != id {
		h.renderError(w, r, http.StatusBadGateway, "Delete failed", "The broker returned an invalid delete response.")
		return
	}
	h.backupsPage(w, r, csrf, http.StatusOK, "Backup deleted: "+id, "", nil)
}
