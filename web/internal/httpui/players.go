package httpui

import (
	"context"
	"net/http"
	"regexp"
	"time"
)

var playerName = regexp.MustCompile(`^[A-Za-z0-9_]{3,16}$`)

type statValue struct {
	Label string
	Value int64
}

type playerStat struct {
	Name   string
	Status string
	Values []statValue
}

var statLabels = []struct{ key, label string }{
	{"deaths", "Deaths"}, {"total_kills", "Total kills"}, {"mob_kills", "Mob kills"},
	{"player_kills", "Player kills"}, {"playtime_ticks", "Playtime (ticks)"},
	{"distance_cm", "Distance (cm)"}, {"mined", "Mined"}, {"diamonds", "Diamonds"},
	{"debris", "Ancient debris"}, {"crafted", "Crafted"}, {"picked_up", "Picked up"},
	{"jumps", "Jumps"},
}

func (h *Handler) playersPage(w http.ResponseWriter, r *http.Request, csrf string, status int, output string) {
	server := h.fetchStatus(r.Context())
	data := &pageData{
		Page: "players", Title: "Players", Theme: themeFromRequest(r), CSRF: csrf,
		PlayersReady: server.State == "running", PlayersOutput: output,
	}
	if data.PlayersReady {
		ctx, cancel := context.WithTimeout(r.Context(), 20*time.Second)
		defer cancel()
		response, err := h.broker.CallV2(ctx, "players.online", map[string]any{})
		if err != nil {
			data.PlayersError = describeTransportError(err)
		} else if !response.OK {
			data.PlayersError = brokerErrorInfo(response).message
		} else {
			count, countOK := response.Result["online"].(float64)
			max, maxOK := response.Result["max"].(float64)
			names, namesOK := response.Result["names"].([]any)
			if !countOK || !maxOK || !namesOK || count < 0 || max < count || count != float64(len(names)) || max > 100000 {
				data.PlayersError = "The server returned an invalid player list."
			} else {
				data.PlayersCount, data.PlayersMax = int(count), int(max)
				for _, value := range names {
					name, ok := value.(string)
					if !ok || !playerName.MatchString(name) {
						data.PlayersError = "The server returned an invalid player list."
						data.Players = nil
						break
					}
					data.Players = append(data.Players, name)
				}
			}
		}
		statsResponse, statsErr := h.broker.CallV2(ctx, "players.stats", map[string]any{})
		if statsErr != nil {
			data.StatsError = describeTransportError(statsErr)
		} else if !statsResponse.OK {
			data.StatsError = brokerErrorInfo(statsResponse).message
		} else if players, ok := statsResponse.Result["players"].([]any); !ok || len(players) > 500 {
			data.StatsError = "The server returned invalid player statistics."
		} else {
			for _, raw := range players {
				record, ok := raw.(map[string]any)
				if !ok {
					data.StatsError = "The server returned invalid player statistics."
					break
				}
				name, validName := record["name"].(string)
				state, validState := record["status"].(string)
				if !validName || len(name) > 64 || !validState ||
					(state != "supported" && state != "unsupported" && state != "unavailable") {
					data.StatsError = "The server returned invalid player statistics."
					break
				}
				player := playerStat{Name: name, Status: state}
				for _, field := range statLabels {
					value, ok := record[field.key].(float64)
					if !ok || value < 0 || value > 1e15 || value != float64(int64(value)) {
						data.StatsError = "The server returned invalid player statistics."
						break
					}
					player.Values = append(player.Values, statValue{field.label, int64(value)})
				}
				if data.StatsError != "" {
					break
				}
				data.Stats = append(data.Stats, player)
			}
			if data.StatsError != "" {
				data.Stats = nil
			}
		}
	}
	h.render(w, r, status, "players-page", data)
}

func (h *Handler) handlePlayersGet(w http.ResponseWriter, r *http.Request) {
	_, csrf, ok := h.requireAuth(w, r)
	if ok {
		h.playersPage(w, r, csrf, http.StatusOK, "")
	}
}

func (h *Handler) handlePlayerAction(w http.ResponseWriter, r *http.Request) {
	_, csrf, ok := h.requireAuth(w, r)
	if !ok {
		return
	}
	if !h.parseForm(w, r, maxSmallBody) {
		h.renderError(w, r, http.StatusBadRequest, "Invalid request", "The player request could not be read.")
		return
	}
	if !h.checkOrigin(r) || !h.checkCSRF(r, csrf) {
		h.renderError(w, r, http.StatusForbidden, "Request rejected", "The request origin or security token is invalid.")
		return
	}
	action, name := r.PathValue("action"), r.PostForm.Get("name")
	if !playerName.MatchString(name) || len(r.PostForm["name"]) != 1 ||
		(action != "kick" && action != "ban" && action != "whitelist-add" && action != "whitelist-remove") ||
		((action == "kick" || action == "ban") && (r.PostForm.Get("confirm") != "yes" || len(r.PostForm["confirm"]) != 1)) {
		h.renderError(w, r, http.StatusBadRequest, "Invalid player action", "Choose a player, action, and confirm kick or ban.")
		return
	}
	if !h.allowCommand() {
		h.renderError(w, r, http.StatusTooManyRequests, "Command limit reached", "Wait a minute before sending another player action.")
		return
	}
	if h.fetchStatus(r.Context()).State != "running" {
		h.playersPage(w, r, csrf, http.StatusConflict, "")
		return
	}
	brokerAction := "players." + action
	args := map[string]any{"name": name}
	if action == "whitelist-add" || action == "whitelist-remove" {
		brokerAction = "players.whitelist"
		args["operation"] = action[len("whitelist-"):]
	}
	ctx, cancel := context.WithTimeout(r.Context(), 20*time.Second)
	defer cancel()
	response, err := h.broker.CallV2(ctx, brokerAction, args)
	if err != nil {
		h.renderError(w, r, http.StatusBadGateway, "Player action failed", describeTransportError(err))
		return
	}
	if !response.OK {
		h.renderError(w, r, http.StatusBadGateway, "Player action failed", brokerErrorInfo(response).message)
		return
	}
	output, ok := response.Result["output"].(string)
	if !ok || len(output) > 65536 {
		h.renderError(w, r, http.StatusBadGateway, "Player action failed", "The server returned an invalid response.")
		return
	}
	h.playersPage(w, r, csrf, http.StatusOK, output)
}
