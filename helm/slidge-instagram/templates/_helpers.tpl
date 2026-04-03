{{- define "slidge-instagram.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "slidge-instagram.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "slidge-instagram.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "slidge-instagram.labels" -}}
helm.sh/chart: {{ include "slidge-instagram.chart" . }}
app.kubernetes.io/name: {{ include "slidge-instagram.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "slidge-instagram.selectorLabels" -}}
app.kubernetes.io/name: {{ include "slidge-instagram.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "slidge-instagram.prosodyServiceName" -}}
{{- printf "%s-prosody" (include "slidge-instagram.fullname" .) -}}
{{- end -}}

{{- define "slidge-instagram.authSecretName" -}}
{{- if .Values.auth.existingSecret -}}
{{- .Values.auth.existingSecret -}}
{{- else -}}
{{- printf "%s-auth" (include "slidge-instagram.fullname" .) -}}
{{- end -}}
{{- end -}}

{{- define "slidge-instagram.ingressHost" -}}
{{- default .Values.xmpp.domain .Values.ingress.host -}}
{{- end -}}

{{- define "slidge-instagram.publicHttpUrl" -}}
{{- if .Values.ingress.publicUrl -}}
{{- .Values.ingress.publicUrl -}}
{{- else if .Values.tls.enabled -}}
{{- printf "https://%s/" (include "slidge-instagram.ingressHost" .) -}}
{{- else -}}
{{- printf "http://%s/" (include "slidge-instagram.ingressHost" .) -}}
{{- end -}}
{{- end -}}

{{- define "slidge-instagram.componentJid" -}}
{{- printf "%s.%s" .Values.xmpp.componentSubdomain .Values.xmpp.domain -}}
{{- end -}}

{{- define "slidge-instagram.uploadJid" -}}
{{- printf "%s.%s" .Values.xmpp.uploadSubdomain .Values.xmpp.domain -}}
{{- end -}}

{{- define "slidge-instagram.userJid" -}}
{{- printf "%s@%s" (default "xmpp-user" .Values.auth.username) .Values.xmpp.domain -}}
{{- end -}}

{{- define "slidge-instagram.bridgeHomeDir" -}}
{{- printf "/var/lib/slidge/%s" (include "slidge-instagram.componentJid" .) -}}
{{- end -}}

{{- define "slidge-instagram.registryPullSecretName" -}}
{{- if .Values.image.registryAuth.secretName -}}
{{- .Values.image.registryAuth.secretName -}}
{{- else -}}
{{- printf "%s-registry" (include "slidge-instagram.fullname" .) -}}
{{- end -}}
{{- end -}}

{{- define "slidge-instagram.imagePullSecrets" -}}
{{- if or .Values.image.pullSecrets .Values.image.registryAuth.enabled -}}
imagePullSecrets:
{{- range .Values.image.pullSecrets }}
  - name: {{ .name }}
{{- end }}
{{- if .Values.image.registryAuth.enabled }}
  - name: {{ include "slidge-instagram.registryPullSecretName" $ }}
{{- end }}
{{- end -}}
{{- end -}}
