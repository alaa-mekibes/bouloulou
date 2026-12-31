package httpui

import (
	"context"
	"net/http"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"
)

func (h *Handler) renderConsole(w http.ResponseWriter, r *http.Request, csrf string, status int, output, message string, ran bool) {
	server := h.fetchStatus(r.Context())
	h.render(w, r, status, "console-page", &pageData{
		Page:          "console",
		Title:         "Game console",
		Theme:         themeFromRequest(r),
		CSRF:          csrf,
		ConsoleReady:  server.State == "running",
		ConsoleOutput: output,
		ConsoleError:  message,
		ConsoleRan:    ran,
	})
}

func (h *Handler) handleConsoleGet(w http.ResponseWriter, r *http.Request) {
	_, csrf, ok := h.requireAuth(w, r)
	if !ok {
		return
	}
	h.renderConsole(w, r, csrf, http.StatusOK, "", "", false)
}

func (h *Handler) handleConsolePost(w http.ResponseWriter, r *http.Request) {
	_, csrf, ok := h.requireAuth(w, r)
	if !ok {
		return
	}
	if !h.parseForm(w, r, maxSmallBody) {
		h.renderError(w, r, http.StatusBadRequest, "Invalid request", "The command request could not be read.")
		return
	}
	if !h.checkOrigin(r) || !h.checkCSRF(r, csrf) {
		h.renderError(w, r, http.StatusForbidden, "Request rejected", "The request origin or security token is invalid.")
		return
	}
	command := r.PostForm.Get("command")
	if len(r.PostForm["command"]) != 1 || command == "" || len(command) > 512 ||
		!utf8.ValidString(command) || command != strings.TrimSpace(command) ||
		strings.IndexFunc(command, func(r rune) bool { return !unicode.IsPrint(r) }) >= 0 {
		h.renderError(w, r, http.StatusBadRequest, "Invalid command", "Enter one printable Minecraft command of at most 512 bytes.")
		return
	}
	if !h.allowCommand() {
		h.renderError(w, r, http.StatusTooManyRequests, "Command limit reached", "Wait a minute before sending another game command.")
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 20*time.Second)
	defer cancel()
	response, err := h.broker.CallV2(ctx, "console.execute_rcon", map[string]any{"command": command})
	switch {
	case err != nil:
		h.renderConsole(w, r, csrf, http.StatusBadGateway, "", describeTransportError(err), false)
	case !response.OK:
		h.renderConsole(w, r, csrf, http.StatusBadGateway, "", brokerErrorInfo(response).message, false)
	default:
		output, ok := response.Result["output"].(string)
		if !ok || len(output) > 65536 {
			h.renderConsole(w, r, csrf, http.StatusBadGateway, "", "The server returned an invalid command response.", false)
			return
		}
		h.renderConsole(w, r, csrf, http.StatusOK, output, "", true)
	}
}
