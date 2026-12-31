package httpui

import (
	"embed"
	"html"
	"html/template"
	"regexp"
	"strconv"
	"strings"
)

// The dashboard is deployed to a server without Node, npm, Go or CDN access;
// templates, compiled Tailwind CSS, vendored HTMX and the Lucide icon subset
// are all embedded in the binary.
//
//go:embed templates/*.html
var templatesFS embed.FS

//go:embed static
var staticFS embed.FS

var parsedTemplates = template.Must(template.New("dashboard").Funcs(template.FuncMap{
	"icon":       iconHTML,
	"logLine":    logLineHTML,
	"statIcon":   statIcon,
	"statValue":  statValueLabel,
	"levelClass": progressLevel,
	"confirmView": func(id, title, description, confirm string, destructive bool) any {
		return struct {
			ID, Title, Description, Confirm string
			Destructive                     bool
		}{id, title, description, confirm, destructive}
	},
}).ParseFS(templatesFS, "templates/*.html"))

var (
	logTimePattern  = regexp.MustCompile(`^(\[[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?\])`)
	logErrorPattern = regexp.MustCompile(`(?i)\b(ERROR|SEVERE|FATAL)\b`)
	logWarnPattern  = regexp.MustCompile(`(?i)\bWARN(?:ING)?\b`)
	logDebugPattern = regexp.MustCompile(`(?i)\b(DEBUG|TRACE)\b`)
)

func logLineHTML(line string) template.HTML {
	escaped := html.EscapeString(line)
	level := "info"
	if logErrorPattern.MatchString(line) {
		level = "error"
	} else if logWarnPattern.MatchString(line) {
		level = "warn"
	} else if logDebugPattern.MatchString(line) {
		level = "debug"
	}
	if loc := logTimePattern.FindStringIndex(escaped); loc != nil {
		escaped = `<span class="log-time">` + escaped[:loc[1]] + `</span>` + escaped[loc[1]:]
	}
	return template.HTML(`<span class="log-line log-level-` + level + `">` + escaped + `</span>`)
}

func statIcon(label string) string {
	switch label {
	case "Deaths":
		return "skull"
	case "Total kills", "Mob kills", "Player kills":
		return "swords"
	case "Playtime (ticks)":
		return "clock"
	case "Distance (cm)":
		return "footprints"
	case "Mined":
		return "pickaxe"
	case "Diamonds":
		return "gem"
	case "Ancient debris":
		return "hammer"
	case "Crafted", "Picked up":
		return "package"
	case "Jumps":
		return "activity"
	default:
		return "database"
	}
}

func statValueLabel(label string, value int64) string {
	switch label {
	case "Playtime (ticks)":
		seconds := value / 20
		days := seconds / 86400
		hours := (seconds % 86400) / 3600
		minutes := (seconds % 3600) / 60
		if days > 0 {
			return strconv.FormatInt(days, 10) + "d " + strconv.FormatInt(hours, 10) + "h"
		}
		if hours > 0 {
			return strconv.FormatInt(hours, 10) + "h " + strconv.FormatInt(minutes, 10) + "m"
		}
		if minutes > 0 {
			return strconv.FormatInt(minutes, 10) + "m " + strconv.FormatInt(seconds%60, 10) + "s"
		}
		return strconv.FormatInt(seconds, 10) + "s"
	case "Distance (cm)":
		metres := float64(value) / 100
		if metres >= 1000 {
			return strconv.FormatFloat(metres/1000, 'f', 1, 64) + " km"
		}
		return strconv.FormatFloat(metres, 'f', 0, 64) + " m"
	default:
		return formatCount(value)
	}
}

func formatCount(value int64) string {
	raw := strconv.FormatInt(value, 10)
	if value < 1000 {
		return raw
	}
	var out []byte
	for i, ch := range raw {
		if i > 0 && (len(raw)-i)%3 == 0 {
			out = append(out, ',')
		}
		out = append(out, byte(ch))
	}
	return string(out)
}

func progressLevel(percent float64) string {
	if percent >= 90 {
		return "full"
	}
	if percent >= 75 {
		return "high"
	}
	return "ok"
}

var iconNamePattern = regexp.MustCompile(`^[a-z0-9-]+$`)

// iconHTML returns a Lucide SVG inlined with currentColor and a consistent
// 16px size. Only embedded files in static/icons can be requested.
func iconHTML(name string) template.HTML {
	if !iconNamePattern.MatchString(name) {
		return ""
	}
	data, err := staticFS.ReadFile("static/icons/" + name + ".svg")
	if err != nil {
		return ""
	}
	svg := string(data)
	start := strings.Index(svg, "<svg")
	if start < 0 {
		return ""
	}
	svg = svg[start:]
	svg = strings.Replace(svg, `xmlns="http://www.w3.org/2000/svg"`, "", 1)
	svg = strings.Replace(svg, `width="24"`, `width="16"`, 1)
	svg = strings.Replace(svg, `height="24"`, `height="16"`, 1)
	svg = strings.Replace(svg, `class="`, `aria-hidden="true" focusable="false" class="icon `, 1)
	return template.HTML(svg)
}
