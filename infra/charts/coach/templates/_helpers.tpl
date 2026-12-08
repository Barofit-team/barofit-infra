{{- define "coach.name" -}}
{{- .Values.nameOverride | default .Chart.Name -}}
{{- end -}}

{{- define "coach.labels" -}}
app.kubernetes.io/name: {{ include "coach.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/part-of: barofit
{{- end -}}

{{- define "coach.selectorLabels" -}}
app.kubernetes.io/name: {{ include "coach.name" . }}
{{- end -}}
