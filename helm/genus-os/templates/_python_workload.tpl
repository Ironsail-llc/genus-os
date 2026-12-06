{{/*
Shared workload template for the Python services (engine, bridge,
orchestrator, hooks). Pass:
  .root      — top-level dot
  .component — string key into .root.Values (e.g. "engine")

Optional, for the engine only (all default to the root engine's own values,
so the root engine passes none of them except its tenant):
  .values        — the component's values map (default .root.Values.<component>)
  .name          — resource name (default <fullname>-<component>)
  .tenant        — tenant engine cell id: genus-os/tenant on every label and
                   selector this renders
  .podTenant     — genus-os/tenant on the POD labels only (the root engine:
                   its Deployment selector is immutable and must not gain it)
  .narrowService — also put .podTenant in the Service and PDB selectors, which
                   are mutable (the root engine, once tenant cells exist)
  .workspace     — workspace map, same shape as .root.Values.workspace
  .workspaceKey  — its values path, for error messages (default "workspace")
  .claimName     — workspace PVC name (default genus-os.workspaceClaimName)
  .pinnedEnv     — env that wins over .values.env (the tenant identity)
  .googleSecretName — Secret mounted for googleWorkspace (default
                   <fullname>-engine-google, the VSO-materialized one)

Renders:
  - Deployment
  - Service (ClusterIP)
  - Ingress (if .ingress.enabled)
  - PodDisruptionBudget (if .podDisruptionBudget.enabled)
*/}}
{{- define "genus-os.pythonWorkload" -}}
{{- $root := .root -}}
{{- $component := .component -}}
{{- $cv := .values | default (index $root.Values $component) -}}
{{- if $cv.enabled -}}
{{- $fullName := .name | default (printf "%s-%s" (include "genus-os.fullname" $root) $component | trunc 63 | trimSuffix "-") -}}
{{- $tenant := .tenant | default "" -}}
{{- $podTenant := .podTenant | default $tenant -}}
{{- $selectTenant := $tenant -}}
{{- if and .podTenant .narrowService -}}{{- $selectTenant = .podTenant -}}{{- end -}}
{{- $ws := .workspace | default $root.Values.workspace -}}
{{- $wsKey := .workspaceKey | default "workspace" -}}
{{- $claimName := .claimName | default (include "genus-os.workspaceClaimName" $root) -}}
{{- $gwArgs := dict "root" $root "gw" ($cv.googleWorkspace | default dict) "secretName" (.googleSecretName | default (printf "%s-engine-google" (include "genus-os.fullname" $root))) "checkVault" (not .googleSecretName) -}}
{{- /* The vault's readers: the bridge stores credentials, the engines read them. */ -}}
{{- $vaultReader := has $component (list "engine" "bridge") -}}
{{- $isHooks := eq $component "hooks" -}}
{{- $port := (ternary $cv.port ($cv.service | default dict).port $isHooks) | int -}}
{{- /* hooks serves webhooks only: no workspace, no migrations to wait for. */ -}}
{{- $waitForMigrations := and $root.Values.migrations.enabled (not $isHooks) -}}
{{- $serviceEnv := dict -}}
{{- if eq $component "engine" -}}
{{- $_ := set $serviceEnv "ROBOTHOR_ENGINE_HOST" "0.0.0.0" -}}
{{- $_ := set $serviceEnv "ROBOTHOR_WORKSPACE" $ws.mountPath -}}
{{- $_ := set $serviceEnv "ROBOTHOR_MANIFEST_DIR" (printf "%s/docs/agents" $ws.mountPath) -}}
{{- $_ := set $serviceEnv "ROBOTHOR_ALLOW_EMPTY_FLEET" (toString $ws.allowEmptyFleet) -}}
{{- $_ := set $serviceEnv "ROBOTHOR_MIN_AGENT_COUNT" (toString $ws.minAgentCount) -}}
{{- $_ := set $serviceEnv "ROBOTHOR_REQUIRED_AGENT_IDS" (join "," $ws.requiredAgentIds) -}}
{{- if $root.Values.bridge.enabled -}}
{{- $_ := set $serviceEnv "BRIDGE_URL" (printf "http://%s-bridge:%v" (include "genus-os.fullname" $root) $root.Values.bridge.service.port) -}}
{{- end -}}
{{- if $root.Values.orchestrator.enabled -}}
{{- $_ := set $serviceEnv "ORCHESTRATOR_URL" (printf "http://%s-orchestrator:%v" (include "genus-os.fullname" $root) $root.Values.orchestrator.service.port) -}}
{{- end -}}
{{- end -}}
{{- /* Claude Code jobs (engine.coding): clones, per-job homes and the PR
       reviewer's clones all live under one directory of the writable
       workspace, which is also the only repo root. engine.env may override
       any of these. Tenant cells never inherit the block (engine/tenants.yaml). */ -}}
{{- $coding := dict -}}
{{- if eq $component "engine" -}}{{- $coding = $cv.coding | default dict -}}{{- end -}}
{{- $codingOn := and (eq $component "engine") $coding.enabled -}}
{{- if $codingOn -}}
{{- if or $ws.readOnly $ws.configMap.name -}}
{{- fail "engine.coding.enabled needs a writable workspace volume; workspace.readOnly and workspace.configMap.name leave nowhere to clone" -}}
{{- end -}}
{{- $codingRel := toString ($coding.dir | default "coding") -}}
{{- if or (isAbs $codingRel) (eq (clean $codingRel) ".") (eq (clean $codingRel) "..") (hasPrefix "../" (clean $codingRel)) -}}
{{- fail (printf "engine.coding.dir must be a relative path inside the workspace, got %q" $codingRel) -}}
{{- end -}}
{{- $codingDir := printf "%s/%s" (clean ($ws.mountPath | default "/")) (clean $codingRel) | clean -}}
{{- $_ := set $serviceEnv "ROBOTHOR_CODING_REPO_ROOTS" $codingDir -}}
{{- $_ := set $serviceEnv "ROBOTHOR_CODING_WORKSPACE" (printf "%s/repos" $codingDir) -}}
{{- $_ := set $serviceEnv "ROBOTHOR_PR_REVIEW_CLONE_ROOT" (printf "%s/pr-review" $codingDir) -}}
{{- $_ := set $serviceEnv "ROBOTHOR_CODEX_HOME" (printf "%s/.codex" $codingDir) -}}
{{- $_ := set $serviceEnv "ROBOTHOR_CLAUDE_CODE_AUTH" "token" -}}
{{- end -}}
{{- /* Claude Code's Bash sandbox is bubblewrap: an unprivileged user
       namespace plus a fresh /proc. The runtime's default seccomp profile
       refuses the namespace and its masked /proc refuses the mount, so the
       engine container alone may opt out of both. procMount Unmasked needs a
       pod in its own user namespace (hostUsers: false). Never the init
       containers, never another component. */ -}}
{{- $relaxSandbox := and $codingOn (($coding.sandbox | default dict).relaxPodSecurity) -}}
{{- $containerSecurity := deepCopy $root.Values.global.securityContext -}}
{{- if $relaxSandbox -}}
{{- $_ := set $containerSecurity "procMount" "Unmasked" -}}
{{- $_ := set $containerSecurity "seccompProfile" (($coding.sandbox.seccompProfile) | default (dict "type" "Unconfined")) -}}
{{- end -}}
{{- if eq $component "bridge" -}}
{{- $_ := set $serviceEnv "ROBOTHOR_BRIDGE_HOST" "0.0.0.0" -}}
{{- if $root.Values.orchestrator.enabled -}}
{{- $_ := set $serviceEnv "MEMORY_URL" (printf "http://%s-orchestrator:%v" (include "genus-os.fullname" $root) $root.Values.orchestrator.service.port) -}}
{{- end -}}
{{- if $root.Values.engine.enabled -}}
{{- /* The control Service: it still routes while the engine's /ready fails,
       which one broken manifest is enough for (engine/control-service.yaml). */ -}}
{{- $_ := set $serviceEnv "ROBOTHOR_ENGINE_URL" (include "genus-os.engineControlUrl" $root) -}}
{{- $_ := set $serviceEnv "GENUS_TENANT_ENGINE_URL_TEMPLATE" (include "genus-os.tenantEngineUrlTemplate" $root) -}}
{{- end -}}
{{- with ($root.Values.logs | default dict).url -}}
{{- $_ := set $serviceEnv "GENUS_LOGS_URL" (toString .) -}}
{{- end -}}
{{- /* The bridge gates and routes on the root tenant: it must agree with the
       root engine (and the dashboard) about which tenant that is. */ -}}
{{- $_ := set $serviceEnv "ROBOTHOR_DEFAULT_TENANT" (include "genus-os.rootTenant" $root) -}}
{{- end -}}
{{- /* Tenant switching: the bridge issues the acting token, and every engine
       and the orchestrator (on its memory endpoints) honour it, so one value
       reaches all of them. Rendered only when set, so an unset key leaves the
       code's own default (`off`) in charge. */ -}}
{{- $switchModes := list "off" "observe" "enforce" -}}
{{- if eq $component "orchestrator" -}}
{{- /* Validated (and refused) where the engine and bridge render it, below:
       one failure message, from one place. */ -}}
{{- with ($root.Values.tenancy | default dict).switchMode -}}
{{- if has (toString .) $switchModes -}}
{{- $_ := set $serviceEnv "GENUS_TENANT_SWITCH_MODE" (toString .) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- if has $component (list "engine" "bridge") -}}
{{- $tenancy := $root.Values.tenancy | default dict -}}
{{- with $tenancy.switchMode -}}
{{- if not (has (toString .) $switchModes) -}}
{{- fail (printf "tenancy.switchMode must be one of off, observe, enforce, got %q" (toString .)) -}}
{{- end -}}
{{- $_ := set $serviceEnv "GENUS_TENANT_SWITCH_MODE" (toString .) -}}
{{- end -}}
{{- if hasKey $tenancy "allowInertRls" -}}
{{- if not (kindIs "invalid" $tenancy.allowInertRls) -}}
{{- $_ := set $serviceEnv "GENUS_TENANT_SWITCH_ALLOW_INERT_RLS" (toString $tenancy.allowInertRls) -}}
{{- end -}}
{{- end -}}
{{- /* Remote tools: the bridge forwards a parent agent's call and the
       target engine admits it, so the attestation list reaches the bridge
       and every engine alike. The bridge's own attestations are the ones
       presented to a target. */ -}}
{{- with $tenancy.remoteAttestations -}}
{{- range . -}}
{{- if not (regexMatch "^[a-z][a-z0-9_]{0,31}$" (toString .)) -}}
{{- fail (printf "tenancy.remoteAttestations entries must be lowercase tokens (a letter, then letters, digits or _; at most 32), got %q" (toString .)) -}}
{{- end -}}
{{- end -}}
{{- $_ := set $serviceEnv "GENUS_ORG_REMOTE_ATTESTATIONS" (join "," .) -}}
{{- end -}}
{{- end -}}
{{- if $isHooks -}}
{{- $_ := set $serviceEnv "ROBOTHOR_HOOKS_HOST" "0.0.0.0" -}}
{{- $_ := set $serviceEnv "ROBOTHOR_HOOKS_PORT" (toString $port) -}}
{{- $_ := set $serviceEnv "ROBOTHOR_WEBHOOKS_CONFIG" (printf "%s/webhooks.yaml" (include "genus-os.hooksWebhooksDir" $root)) -}}
{{- end -}}
{{- if eq $component "engine" -}}
{{- with ($cv.inference | default dict) -}}
{{- if .profile -}}
{{- $prof := toString .profile | lower -}}
{{- if not (has $prof (list "cloud" "hybrid" "local")) -}}
{{- fail (printf "engine.inference.profile must be one of cloud, hybrid, local (or empty), got %q" .profile) -}}
{{- end -}}
{{- $_ := set $serviceEnv "ROBOTHOR_INFERENCE_PROFILE" $prof -}}
{{- end -}}
{{- if and .endpoints (gt (len .endpoints) 0) -}}
{{- $_ := set $serviceEnv "ROBOTHOR_INFERENCE_ENDPOINTS" (toJson .endpoints) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- $componentEnv := mergeOverwrite $serviceEnv ($cv.env | default dict) (.pinnedEnv | default dict) -}}
{{- if and (eq $component "engine") $ws.configMap.name $ws.persistence.enabled -}}
{{- fail (printf "%s.configMap.name and %s.persistence.enabled are mutually exclusive" $wsKey $wsKey) -}}
{{- end -}}
{{- /* Import-path directories on the engine's writable workspace: the
       plugin dir and every PYTHONPATH entry under it. Code there runs inside
       the engine with its database and signing credentials, and the engine's
       agents can write the workspace, so each one is mounted again read-only
       over the read-write workspace mount, and an init container creates it
       first as the engine's user (kubelet would create a missing subPath as
       root). Installs go through an install Job that mounts the claim itself. */ -}}
{{- $wsRoot := clean ($ws.mountPath | default "/") -}}
{{- $importDirs := list -}}
{{- if and (eq $component "engine") (not $ws.readOnly) (not $ws.configMap.name) -}}
{{- $candidates := list -}}
{{- with index $componentEnv "ROBOTHOR_PLUGIN_DIR" -}}{{- $candidates = append $candidates (toString .) -}}{{- end -}}
{{- with index $componentEnv "PYTHONPATH" -}}{{- $candidates = concat $candidates (splitList ":" (toString .)) -}}{{- end -}}
{{- range $c := $candidates -}}
{{- if $c -}}
{{- $p := clean $c -}}
{{- if eq $p $wsRoot -}}
{{- fail (printf "%s: the engine import path entry %q is the writable workspace %s, which the engine's agents can write; put plugins in a directory under it (for example %s/.plugins)" $fullName $c $wsRoot $wsRoot) -}}
{{- else if hasPrefix (printf "%s/" $wsRoot) $p -}}
{{- $importDirs = append $importDirs $p -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- $importDirs = $importDirs | uniq | sortAlpha -}}
{{- end -}}
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {{ $fullName }}
  labels:
    {{- include "genus-os.labels" (dict "root" $root "component" $component "tenant" $tenant) | nindent 4 }}
spec:
  replicas: {{ $cv.replicaCount }}
  revisionHistoryLimit: 5
  strategy:
    {{- if $cv.strategy }}
    {{- toYaml $cv.strategy | nindent 4 }}
    {{- else }}
    type: RollingUpdate
    rollingUpdate:
      maxUnavailable: 0
      maxSurge: 1
    {{- end }}
  selector:
    matchLabels:
      {{- include "genus-os.selectorLabels" (dict "root" $root "component" $component "tenant" $tenant) | nindent 6 }}
  template:
    metadata:
      labels:
        {{- include "genus-os.labels" (dict "root" $root "component" $component "tenant" $podTenant) | nindent 8 }}
        {{- with $root.Values.global.podLabels }}{{- toYaml . | nindent 8 }}{{- end }}
        {{- with $cv.podLabels }}{{- toYaml . | nindent 8 }}{{- end }}
      annotations:
        checksum/config: {{ $root.Values.global.imageTag | sha256sum }}
        {{- with $root.Values.global.podAnnotations }}{{- toYaml . | nindent 8 }}{{- end }}
        {{- if $isHooks }}
        checksum/webhooks: {{ include "genus-os.hooksWebhooksYaml" $root | sha256sum }}
        {{- end }}
        {{- with $cv.podAnnotations }}{{- toYaml . | nindent 8 }}{{- end }}
    spec:
      serviceAccountName: {{ include "genus-os.serviceAccountName" (dict "root" $root "component" $component) }}
      # Never auto-mount the API token into the privileged application
      # container. A short-lived projected token is mounted only into the
      # migration watcher init container below.
      automountServiceAccountToken: false
      {{- if $relaxSandbox }}
      # Its own user namespace: procMount Unmasked requires it (engine.coding.sandbox).
      hostUsers: false
      {{- end }}
      {{- with $root.Values.global.imagePullSecrets }}
      imagePullSecrets:
        {{- range . }}
        - name: {{ . }}
        {{- end }}
      {{- end }}
      securityContext:
        {{- toYaml $root.Values.global.podSecurityContext | nindent 8 }}
      {{- $ns := include "genus-os.nodeSelector" (dict "root" $root "component" $component "values" $cv) }}
      {{- if $ns | trim }}
      nodeSelector:
        {{- $ns | nindent 8 }}
      {{- end }}
      {{- $tols := include "genus-os.tolerations" (dict "root" $root "component" $component "values" $cv) }}
      {{- if $tols | trim }}
      tolerations:
        {{- $tols | nindent 8 }}
      {{- end }}
      {{- $aff := include "genus-os.affinity" (dict "root" $root "component" $component "values" $cv "tenant" $tenant) }}
      {{- if $aff | trim }}
      affinity:
        {{- $aff | nindent 8 }}
      {{- end }}
      {{- if or $waitForMigrations $importDirs }}
      initContainers:
      {{- end }}
      {{- if $waitForMigrations }}
      # Block on the migration Job for this release. Pattern doc:
      # https://github.com/Ironsail-llc/aws-infrastucture/blob/main/docs/helm-db-migrations.md
        - name: wait-for-migrations
          image: "{{ $root.Values.kubectl.image.repository }}:{{ $root.Values.kubectl.image.tag }}"
          imagePullPolicy: {{ $root.Values.kubectl.image.pullPolicy }}
          securityContext:
            {{- toYaml $root.Values.global.securityContext | nindent 12 }}
          env:
            - name: JOB_NAME
              value: {{ include "genus-os.migrationJobName" $root }}
            - name: WAIT_TIMEOUT_SECONDS
              value: {{ $root.Values.migrations.waitTimeoutSeconds | quote }}
            - name: MISSING_JOB_GRACE_SECONDS
              value: {{ $root.Values.migrations.missingJobGraceSeconds | quote }}
          command:
            - sh
            - -c
            - |
              # The wait is BOUNDED and fails loudly. The old version looped
              # `while true` and swallowed kubectl's stderr, so "Job deleted by
              # TTL" and "RBAC forbids reading this Job" were indistinguishable
              # from "Job still running" -- pods sat in Init:0/1 for weeks,
              # which in turn wedged Karpenter behind their PodDisruptionBudget.
              echo "Waiting for migration Job $JOB_NAME (timeout ${WAIT_TIMEOUT_SECONDS}s)..."
              start=$(date +%s)
              while true; do
                elapsed=$(( $(date +%s) - start ))
                if status=$(kubectl get job "$JOB_NAME" \
                      -o jsonpath='{.status.conditions[?(@.type=="Complete")].status}|{.status.conditions[?(@.type=="Failed")].status}' 2>/dev/null); then
                  case "$status" in
                    True\|*) echo "Migration Job $JOB_NAME complete."; exit 0 ;;
                    *\|True) echo "Migration Job $JOB_NAME failed; aborting pod start."; exit 1 ;;
                  esac
                elif [ "$elapsed" -ge "$MISSING_JOB_GRACE_SECONDS" ]; then
                  echo "Migration Job $JOB_NAME is not readable after ${elapsed}s."
                  echo "It was deleted (ttlSecondsAfterFinished?) or this ServiceAccount cannot read it."
                  kubectl get job "$JOB_NAME" || true
                  exit 1
                fi
                if [ "$elapsed" -ge "$WAIT_TIMEOUT_SECONDS" ]; then
                  echo "Migration Job $JOB_NAME did not finish within ${WAIT_TIMEOUT_SECONDS}s; aborting pod start."
                  exit 1
                fi
                sleep 3
              done
          volumeMounts:
            - name: tmp
              mountPath: /tmp
            - name: migration-api-token
              mountPath: /var/run/secrets/kubernetes.io/serviceaccount
              readOnly: true
          resources:
            {{- toYaml $root.Values.global.initContainerResources | nindent 12 }}
      {{- end }}
      {{- if $importDirs }}
        # Creates each read-only import-path directory before the engine
        # starts, owned by the engine's user rather than by kubelet's root.
        - name: plugin-dirs
          image: {{ include "genus-os.image" (dict "root" $root "component" $component "values" $cv) }}
          imagePullPolicy: {{ include "genus-os.imagePullPolicy" (dict "root" $root "component" $component "values" $cv) }}
          securityContext:
            {{- toYaml $root.Values.global.securityContext | nindent 12 }}
          {{- /* Create each import-path directory, and refuse one that is, or
                 sits under, a symlink: a read-only mount of a link would be a
                 read-only view of a directory still writable through the
                 workspace mount. pwd -P resolves every component; find refuses a
                 symlink anywhere inside (wheels ship none) and a file with a
                 second hard link (the image installs with UV_LINK_MODE=copy). */}}
          command:
            {{- toYaml (concat (list "sh" "-c" "for d in \"$@\"; do if [ -L \"$d\" ]; then echo \"plugin-dirs: $d is a symlink; remove it (inspect what it held) before starting\" >&2; exit 1; fi; mkdir -p -- \"$d\" || exit 1; if [ \"$(cd -- \"$d\" && pwd -P)\" != \"$d\" ]; then echo \"plugin-dirs: $d resolves through a symlink; refusing\" >&2; exit 1; fi; if [ -n \"$(find \"$d\" -type l -print 2>/dev/null | head -n 1)\" ]; then echo \"plugin-dirs: $d contains a symlink; remove it (inspect where it points) before starting\" >&2; exit 1; fi; if [ -n \"$(find \"$d\" -type f -links +1 -print 2>/dev/null | head -n 1)\" ]; then echo \"plugin-dirs: $d holds a hardlinked file; reinstall its plugins into a fresh directory before starting\" >&2; exit 1; fi; done" "plugin-dirs") $importDirs) | nindent 12 }}
          volumeMounts:
            - name: workspace
              mountPath: {{ $ws.mountPath | quote }}
          resources:
            {{- toYaml $root.Values.global.initContainerResources | nindent 12 }}
      {{- end }}
      containers:
        - name: {{ $component }}
          image: {{ include "genus-os.image" (dict "root" $root "component" $component "values" $cv) }}
          imagePullPolicy: {{ include "genus-os.imagePullPolicy" (dict "root" $root "component" $component "values" $cv) }}
          securityContext:
            {{- toYaml $containerSecurity | nindent 12 }}
          {{- with $cv.command }}
          command:
            {{- toYaml . | nindent 12 }}
          {{- end }}
          {{- with $cv.workingDir }}
          workingDir: {{ . | quote }}
          {{- end }}
          ports:
            - name: http
              containerPort: {{ $port }}
              protocol: TCP
          env:
            {{- include "genus-os.commonEnv" $root | nindent 12 }}
            {{- with include "genus-os.dbCaEnv" $root | trim }}{{ . | nindent 12 }}{{- end }}
            {{- if eq $component "engine" }}
            {{- with include "genus-os.googleWorkspaceEnv" $gwArgs | trim }}{{ . | nindent 12 }}{{- end }}
            {{- end }}
            {{- if $vaultReader }}
            {{- with include "genus-os.vaultKeyEnv" $root | trim }}{{ . | nindent 12 }}{{- end }}
            {{- end }}
            {{- range $k, $v := $componentEnv }}
            - name: {{ $k }}
              value: {{ $v | quote }}
            {{- end }}
          envFrom:
            {{- include "genus-os.envFromSecret" (dict "root" $root "component" $component "values" $cv "tenant" $tenant) | nindent 12 }}
          {{- $liveness := include "genus-os.httpProbe" (dict "root" $root "component" $component "values" $cv "probe" "liveness" "port" "http") }}
          {{- if $liveness | trim }}
          livenessProbe:
            {{- $liveness | nindent 12 }}
          {{- end }}
          {{- $readiness := include "genus-os.httpProbe" (dict "root" $root "component" $component "values" $cv "probe" "readiness" "port" "http") }}
          {{- if $readiness | trim }}
          readinessProbe:
            {{- $readiness | nindent 12 }}
          {{- end }}
          volumeMounts:
            {{- if eq $component "engine" }}
            - name: workspace
              mountPath: {{ $ws.mountPath | quote }}
              readOnly: {{ or $ws.readOnly (ne $ws.configMap.name "") }}
            {{- range $dir := $importDirs }}
            - name: workspace
              mountPath: {{ $dir | quote }}
              subPath: {{ trimPrefix (printf "%s/" $wsRoot) $dir | quote }}
              readOnly: true
            {{- end }}
            {{- end }}
            {{- if $isHooks }}
            - name: webhooks
              mountPath: {{ include "genus-os.hooksWebhooksDir" $root }}
              readOnly: true
            {{- end }}
            {{- with $cv.extraVolumeMounts }}
            {{- toYaml . | nindent 12 }}
            {{- end }}
            - name: tmp
              mountPath: /tmp
            - name: runtime-cache
              mountPath: /app/.cache
            {{- with include "genus-os.dbCaVolumeMount" $root | trim }}{{ . | nindent 12 }}{{- end }}
            {{- if eq $component "engine" }}
            {{- with include "genus-os.googleWorkspaceVolumeMount" $gwArgs | trim }}{{ . | nindent 12 }}{{- end }}
            {{- end }}
            {{- if $vaultReader }}
            {{- with include "genus-os.vaultKeyVolumeMount" $root | trim }}{{ . | nindent 12 }}{{- end }}
            {{- end }}
          resources:
            {{- toYaml $cv.resources | nindent 12 }}
      volumes:
        {{- if eq $component "engine" }}
        - name: workspace
          {{- if $ws.configMap.name }}
          configMap:
            name: {{ $ws.configMap.name }}
            {{- with $ws.configMap.items }}
            items:
              {{- toYaml . | nindent 14 }}
            {{- end }}
          {{- else if $ws.persistence.enabled }}
          persistentVolumeClaim:
            claimName: {{ $claimName }}
          {{- else }}
          emptyDir: {}
          {{- end }}
        {{- end }}
        {{- if $isHooks }}
        - name: webhooks
          configMap:
            name: {{ $fullName }}-webhooks
        {{- end }}
        {{- with $cv.extraVolumes }}
        {{- toYaml . | nindent 8 }}
        {{- end }}
        - name: tmp
          emptyDir: {}
        - name: runtime-cache
          emptyDir: {}
        {{- with include "genus-os.dbCaVolume" $root | trim }}{{ . | nindent 8 }}{{- end }}
        {{- if eq $component "engine" }}
        {{- with include "genus-os.googleWorkspaceVolume" $gwArgs | trim }}{{ . | nindent 8 }}{{- end }}
        {{- end }}
        {{- if $vaultReader }}
        {{- with include "genus-os.vaultKeyVolume" $root | trim }}{{ . | nindent 8 }}{{- end }}
        {{- end }}
        {{- if $waitForMigrations }}
        - name: migration-api-token
          projected:
            defaultMode: 0400
            sources:
              - serviceAccountToken:
                  path: token
                  expirationSeconds: 600
              - configMap:
                  name: kube-root-ca.crt
                  items:
                    - key: ca.crt
                      path: ca.crt
              - downwardAPI:
                  items:
                    - path: namespace
                      fieldRef:
                        fieldPath: metadata.namespace
        {{- end }}
---
apiVersion: v1
kind: Service
metadata:
  name: {{ $fullName }}
  labels:
    {{- include "genus-os.labels" (dict "root" $root "component" $component "tenant" $tenant) | nindent 4 }}
  {{- with ($cv.service | default dict).annotations }}
  annotations:
    {{- toYaml . | nindent 4 }}
  {{- end }}
spec:
  type: ClusterIP
  ports:
    - name: http
      port: {{ $port }}
      targetPort: http
      protocol: TCP
  selector:
    {{- include "genus-os.selectorLabels" (dict "root" $root "component" $component "tenant" $selectTenant) | nindent 4 }}
{{- if and $cv.ingress $cv.ingress.enabled }}
---
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: {{ $fullName }}
  labels:
    {{- include "genus-os.labels" (dict "root" $root "component" $component "tenant" $tenant) | nindent 4 }}
  {{- with $cv.ingress.annotations }}
  annotations:
    {{- toYaml . | nindent 4 }}
  {{- end }}
spec:
  ingressClassName: {{ $cv.ingress.className }}
  rules:
    - host: {{ required (printf "%s.ingress.host is required when %s.ingress.enabled" $component $component) $cv.ingress.host }}
      http:
        paths:
          - path: /
            pathType: Prefix
            backend:
              service:
                name: {{ $fullName }}
                port:
                  number: {{ $port }}
  {{- with $cv.ingress.tls }}
  tls:
    {{- toYaml . | nindent 4 }}
  {{- end }}
{{- end }}
{{- if and $cv.podDisruptionBudget $cv.podDisruptionBudget.enabled }}
---
apiVersion: policy/v1
kind: PodDisruptionBudget
metadata:
  name: {{ $fullName }}
  labels:
    {{- include "genus-os.labels" (dict "root" $root "component" $component "tenant" $tenant) | nindent 4 }}
spec:
  minAvailable: {{ $cv.podDisruptionBudget.minAvailable }}
  unhealthyPodEvictionPolicy: AlwaysAllow
  selector:
    matchLabels:
      {{- include "genus-os.selectorLabels" (dict "root" $root "component" $component "tenant" $selectTenant) | nindent 6 }}
{{- end }}
{{- end }}
{{- end -}}
