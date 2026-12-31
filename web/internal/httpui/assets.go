package httpui

import (
	"embed"
	"html/template"
	"regexp"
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
	"icon": iconHTML,
}).ParseFS(templatesFS, "templates/*.html"))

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
