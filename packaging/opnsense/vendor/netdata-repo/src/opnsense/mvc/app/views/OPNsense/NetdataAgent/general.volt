{# SPDX-License-Identifier: GPL-3.0-or-later #}
<div class="content-box" id="nd-agent">
    <div class="content-box-main" style="padding: 18px 22px">
        <div class="pull-right">
            <button type="button" class="btn btn-default" id="nd-refresh">
                <i class="fa fa-refresh"></i> {{ lang._('Refresh') }}
            </button>
        </div>
        <h3 style="margin-top: 6px"><i class="fa fa-line-chart"></i> {{ lang._('Netdata Agent') }} &nbsp;<span id="nd-state" class="label label-default" aria-live="polite"></span></h3>
        <p class="text-muted">{{ lang._('Lab only · One Agent per appliance. This plugin uses a signed repository on loopback.') }}</p>
        <div class="alert alert-warning" id="nd-message" role="alert" style="display:none"></div>
        <div class="alert alert-success" id="nd-saved" role="status" style="display:none">{{ lang._('Service settings applied.') }}</div>
        <div id="nd-busy" role="status"><i class="fa fa-spinner fa-spin"></i> {{ lang._('Working…') }}</div>
        <div id="nd-install" style="display:none">
            <p>{{ lang._('Install and start netdata-agent on loopback. The plugin checks for Agent and plugin updates separately from firmware.') }}</p>
        </div>
        <div id="nd-details" style="display:none">
            <table class="table" style="margin: 16px 0">
                <tbody>
                    <tr><th class="col-sm-3">{{ lang._('Package') }}</th><td id="nd-package"></td></tr>
                    <tr><th>{{ lang._('Update repository') }}</th><td id="nd-feed"></td></tr>
                    <tr><th>{{ lang._('Configured endpoint') }}</th><td id="nd-endpoint"></td></tr>
                </tbody>
            </table>
            <p class="alert alert-warning" id="nd-repair">{{ lang._('Check the settings below and repair the installation to restore the update repository and package protection. Then start the Agent if needed.') }}</p>
            <div id="nd-controls">
                <button class="btn btn-default" type="button" data-action="start"><i class="fa fa-play"></i> {{ lang._('Start') }}</button>
                <button class="btn btn-default" type="button" data-action="restart"><i class="fa fa-repeat"></i> {{ lang._('Restart') }}</button>
                <button class="btn btn-default" type="button" data-action="stop"><i class="fa fa-stop"></i> {{ lang._('Stop') }}</button>
            </div>
        </div>
        <div id="nd-config" style="display:none">
            <hr>
            <h4>{{ lang._('Service settings') }}</h4>
            <form id="nd-settings" class="form-horizontal">
                <div class="form-group">
                    <label class="col-sm-3 control-label" for="nd-enabled">{{ lang._('Startup') }}</label>
                    <div class="col-sm-8 checkbox">
                        <label><input type="checkbox" id="nd-enabled"> {{ lang._('Start automatically on boot') }}</label>
                    </div>
                </div>
                <div class="form-group">
                    <label class="col-sm-3 control-label" for="nd-port">{{ lang._('Loopback port') }}</label>
                    <div class="col-sm-8">
                        <input class="form-control" style="max-width:12em" id="nd-port" type="number" min="1024" max="65535" required>
                        <span class="help-block">{{ lang._('Changing the port restarts a running Agent. A stopped Agent stays stopped.') }}</span>
                    </div>
                </div>
                <div class="form-group">
                    <div class="col-sm-offset-3 col-sm-8">
                        <button type="submit" class="btn btn-primary" data-action="install">{{ lang._('Install Agent') }}</button>
                        <button type="submit" class="btn btn-primary" data-action="repair">{{ lang._('Repair installation') }}</button>
                        <button type="submit" class="btn btn-primary" data-action="apply">{{ lang._('Apply settings') }}</button>
                    </div>
                </div>
            </form>
        </div>
        <div id="nd-history" style="display:none">
            <hr>
            <h4>{{ lang._('Updates') }}</h4>
            <p id="nd-result" role="status" aria-live="polite"></p>
            <div id="nd-results">
                <table class="table">
                    <thead>
                        <tr>
                            <th class="col-sm-3">{{ lang._('Component') }}</th>
                            <th>{{ lang._('Installed') }}</th>
                            <th>{{ lang._('Available at last check') }}</th>
                        </tr>
                    </thead>
                    <tbody>
                        <tr><th>{{ lang._('Agent') }}</th><td id="nd-agent-now"></td><td id="nd-agent-offer"></td></tr>
                        <tr><th>{{ lang._('Plugin') }}</th><td id="nd-plugin-now"></td><td id="nd-plugin-offer"></td></tr>
                        <tr><th>{{ lang._('Last successful check') }}</th><td colspan="2" id="nd-checked"></td></tr>
                        <tr><th>{{ lang._('Last successful update') }}</th><td colspan="2" id="nd-upgraded"></td></tr>
                        <tr><th>{{ lang._('Next automatic check') }}</th><td colspan="2" id="nd-next"></td></tr>
                        <tr id="nd-failure"><th>{{ lang._('Last failure') }}</th><td colspan="2" id="nd-error"></td></tr>
                    </tbody>
                </table>
                <div id="nd-manual">
                    <button class="btn btn-default" type="button" data-action="check">
                        <i class="fa fa-search"></i> {{ lang._('Check now') }}
                    </button>
                    <button class="btn btn-primary" type="button" id="nd-update">{{ lang._('Update now…') }}</button>
                </div>
                <div class="alert alert-warning" id="nd-update-confirm" style="display:none">
                    <p>{{ lang._('Check again and install all available plugin and Agent updates immediately? This bypasses the automatic schedule and may restart the Agent. Avoid overlapping firmware maintenance.') }}</p>
                    <button class="btn btn-primary" type="button" id="nd-proceed">{{ lang._('Update now') }}</button>
                    <button class="btn btn-default" type="button" id="nd-back">{{ lang._('Cancel') }}</button>
                </div>
            </div>
        </div>
        <div id="nd-updates" style="display:none">
            <hr>
            <h4>{{ lang._('Automatic updates') }}</h4>
            <form id="nd-schedule" class="form-horizontal">
                <div class="form-group">
                    <label class="col-sm-3 control-label" for="nd-auto">{{ lang._('Updates') }}</label>
                    <div class="col-sm-8 checkbox">
                        <label><input type="checkbox" id="nd-auto"> {{ lang._('Update the plugin and installed Agent automatically') }}</label>
                        <span class="help-block">{{ lang._('This schedule is independent of firmware updates and Agent startup.') }}</span>
                    </div>
                </div>
                <div class="form-group">
                    <label class="col-sm-3 control-label" for="nd-from">{{ lang._('Daily window') }}</label>
                    <div class="col-sm-8">
                        <div class="form-inline">
                            <input id="nd-from" class="form-control" type="time" required>
                            <label for="nd-until">{{ lang._('to') }}</label>
                            <input id="nd-until" class="form-control" type="time" required>
                            <span id="nd-zone" class="text-muted"></span>
                        </div>
                        <span class="help-block">{{ lang._('An earlier end time means the following day. An installation already in progress can finish after the window closes.') }}</span>
                        <div class="checkbox">
                            <label><input type="checkbox" id="nd-spread"> {{ lang._('Randomize the start time within this window for each appliance') }}</label>
                        </div>
                    </div>
                </div>
                <div class="form-group">
                    <div class="col-sm-offset-3 col-sm-8">
                        <button type="submit" class="btn btn-primary">{{ lang._('Save update schedule') }}</button>
                        <span id="nd-schedule-saved" class="text-success" role="status" style="display:none">{{ lang._('Schedule saved.') }}</span>
                    </div>
                </div>
            </form>
        </div>
        <div id="nd-retire" style="display:none">
            <hr>
            <button class="btn btn-default text-danger" type="button" id="nd-remove">{{ lang._('Remove Agent…') }}</button>
            <div class="alert alert-warning" id="nd-confirm" style="display:none">
                <p>{{ lang._('Stop and remove netdata-agent and pause scheduled updates? Local data and plugin settings will be kept. Back up the appliance first.') }}</p>
                <button class="btn btn-danger" type="button" data-action="remove">{{ lang._('Remove Agent') }}</button>
                <button class="btn btn-default" type="button" id="nd-cancel">{{ lang._('Cancel') }}</button>
            </div>
        </div>
    </div>
</div>

<script>
$(function () {
    const page = $('#nd-agent');
    const state = $('#nd-state');
    const message = $('#nd-message');
    let busy = false;
    let submitAction = '';
    let poll;
    let requestId = 0;
    let following = false;
    let failures = 0;
    let editingSchedule = false;

    function displayUpdates(data) {
        const info = data.updates || {};
        const op = info.operation || {};
        const active = data.state === 'updating';
        const never = "{{ lang._('Never') }}";
        const when = value => value ? value.replace('T', ' ') : never;
        const outcomes = {
            available: "{{ lang._('Updates available.') }}",
            current: "{{ lang._('No newer versions found at the last check.') }}",
            updated: "{{ lang._('Update installed and verified.') }}",
            deferred: "{{ lang._('Installation deferred after the schedule changed or the window closed.') }}",
            failed: "{{ lang._('Last attempt failed. Version information may be out of date.') }}",
            interrupted: "{{ lang._('Last attempt interrupted. Verify the installed versions.') }}"
        };
        $('#nd-history').toggle(active || Boolean(info.installed));
        $('#nd-results').toggle(!active);
        $('#nd-manual').show();
        $('#nd-update-confirm').hide();
        if (active) {
            $('#nd-result').text(op.action === 'check' ? "{{ lang._('Checking the signed catalog…') }}" :
                "{{ lang._('Update in progress. This page will refresh automatically.') }}");
            return;
        }
        if (!info.installed) return;
        $('#nd-result').text(outcomes[op.state] || "{{ lang._('No checks recorded yet.') }}");
        const versions = info.available || {};
        const noOffer = info.last_check ? '—' : "{{ lang._('Unknown') }}";
        $('#nd-agent-now').text(info.installed['netdata-agent']);
        $('#nd-plugin-now').text(info.installed['os-netdata-repo']);
        $('#nd-agent-offer').text(versions['netdata-agent'] || noOffer);
        $('#nd-plugin-offer').text(versions['os-netdata-repo'] || noOffer);
        $('#nd-checked').text(when(info.last_check && info.last_check.at));
        const latest = info.last_update;
        $('#nd-upgraded').text(latest ? when(latest.at) + ' · ' +
            Object.entries(latest.versions).map(([name, version]) => name + ' ' + version).join(', ') : never);
        $('#nd-next').text(info.next_check ? when(info.next_check) : "{{ lang._('Disabled') }}");
        const failed = info.last_failure;
        $('#nd-failure').toggle(Boolean(failed));
        if (failed) $('#nd-error').text(when(failed.finished || failed.started) + ' · ' + failed.message);
    }

    function display(data) {
        const ready = data.state === 'installed';
        const repair = data.state === 'repair';
        const available = data.state === 'available';
        $('#nd-install').toggle(available);
        $('#nd-details').toggle(ready || repair);
        $('#nd-retire').toggle(ready || repair || data.state === 'cleanup');
        $('#nd-config').toggle(ready || repair || available);
        $('#nd-updates').toggle(Boolean(data.schedule));
        displayUpdates(data);
        if (data.schedule && !editingSchedule) {
            $('#nd-auto').prop('checked', data.schedule.automatic === '1');
            $('#nd-from').val(data.schedule.windowstart);
            $('#nd-until').val(data.schedule.windowend);
            $('#nd-spread').prop('checked', data.schedule.randomize === '1');
            $('#nd-zone').text(data.timezone);
        }
        $('#nd-repair').toggle(repair);
        $('#nd-controls').toggle(ready);
        $('#nd-confirm').hide();
        $('#nd-remove').show();
        submitAction = ready ? 'apply' : repair ? 'repair' : 'install';
        $('#nd-settings button').hide().filter('[data-action="' + submitAction + '"]').show();
        const values = data.config || data.saved;
        if (values) {
            $('#nd-enabled').prop('checked', values.enabled === '1');
            $('#nd-port').val(values.port);
        }
        const healthy = ready && data.healthy;
        state.toggleClass('label-success', Boolean(healthy)).toggleClass('label-default', !healthy);
        if (ready || repair) {
            $('#nd-package').text('netdata-agent ' + data.version);
            $('#nd-feed').text(data.feed ? "{{ lang._('NetdataLab · Isolated from firmware') }}" : "{{ lang._('NetdataLab · Check repository settings') }}");
            $('#nd-endpoint').text(data.config ? '127.0.0.1:' + data.config.port : '—');
            state.text(repair ? "{{ lang._('Repair needed') }}" : healthy ? "{{ lang._('Running') }}" :
                data.running ? "{{ lang._('Unhealthy') }}" : "{{ lang._('Stopped') }}");
            page.find('[data-action="start"]').toggle(!data.running);
            page.find('[data-action="stop"],[data-action="restart"]').toggle(Boolean(data.running));
        } else {
            state.text(data.state === 'updating' ? "{{ lang._('Updating') }}" :
                data.state === 'cleanup' ? "{{ lang._('Removal interrupted. Use Remove Agent to finish cleanup.') }}" :
                available ? "{{ lang._('Not installed') }}" : "{{ lang._('Unavailable') }}");
        }
    }

    function request(action, settings) {
        if (busy) return;
        clearTimeout(poll);
        const id = ++requestId;
        const checking = action === 'status';
        const background = following && checking;
        busy = !background;
        if (action === 'update' || action === 'check') following = true;
        message.hide();
        $('#nd-saved, #nd-schedule-saved').hide();
        if (!background) page.find('button,input').prop('disabled', true);
        $('#nd-busy').toggle(!background);
        const url = '/api/netdataagent/general/' + (checking ? 'status' : 'manage');
        ajaxCall(url, Object.assign({action: action}, settings), function (data, status) {
            // A schedule save can supersede an in-flight poll. Ignore the older reply.
            if (id !== requestId) return;
            busy = false;
            page.find('button,input').prop('disabled', false);
            $('#nd-busy').hide();
            if (status !== 'success' || !data || !data.state || data.message) {
                const reason = data && data.message || "{{ lang._('Request failed. Check the service and refresh.') }}";
                if (following && checking && ++failures < 20) {
                    poll = setTimeout(() => request('status'), 2000);
                    message.text("{{ lang._('Waiting for the plugin to respond…') }}").show();
                    return;
                }
                following = false;
                if (!checking) {
                    request('status');
                } else {
                    display({});
                }
                message.text(reason).show();
                return;
            }
            failures = 0;
            following = data.state === 'updating';
            if (action === 'schedule') editingSchedule = false;
            display(data);
            if (following) poll = setTimeout(() => request('status'), 2000);
            $('#nd-saved').toggle(action === 'apply');
            $('#nd-schedule-saved').toggle(action === 'schedule');
        });
    }

    $('#nd-refresh').on('click', function () {
        if (busy) return;
        editingSchedule = false;
        request('status');
    });
    $('#nd-schedule input').on('input change', () => { editingSchedule = true; });
    $('#nd-update, #nd-back').on('click', function () {
        $('#nd-manual, #nd-update-confirm').toggle();
    });
    $('#nd-proceed').on('click', () => request('update', {confirm: '1'}));
    $('#nd-schedule').on('submit', function (event) {
        event.preventDefault();
        request('schedule', {
            automatic: $('#nd-auto').prop('checked') ? '1' : '0',
            windowstart: $('#nd-from').val(),
            windowend: $('#nd-until').val(),
            randomize: $('#nd-spread').prop('checked') ? '1' : '0'
        });
    });
    page.find('button[type="button"][data-action]').on('click', function () { request(this.dataset.action); });
    $('#nd-remove, #nd-cancel').on('click', function () {
        $('#nd-confirm').toggle();
        $('#nd-remove').toggle();
    });
    $('#nd-settings').on('submit', function (event) {
        event.preventDefault();
        request(submitAction, {enabled: $('#nd-enabled').prop('checked') ? '1' : '0', port: $('#nd-port').val()});
    });
    request('status');
});
</script>
