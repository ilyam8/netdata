<?php
// SPDX-License-Identifier: GPL-3.0-or-later

namespace OPNsense\NetdataAgent\Api;

use OPNsense\Base\ApiControllerBase;
use OPNsense\Core\Backend;
use OPNsense\Core\Config;
use OPNsense\NetdataAgent\General;
use OPNsense\NetdataAgent\Schedule;

class GeneralController extends ApiControllerBase
{
    private const SCHEDULE_FIELDS = ['automatic', 'windowstart', 'windowend', 'randomize'];

    private function saveSchedule(Schedule $model): ?string
    {
        foreach (self::SCHEDULE_FIELDS as $field) {
            $value = $this->request->getPost($field);
            if (!is_string($value)) {
                return gettext('Provide all automatic update settings.');
            }
            if (in_array($field, ['automatic', 'randomize'], true)) {
                if (!in_array($value, ['0', '1'], true)) {
                    return gettext('Invalid automatic update switch.');
                }
            } elseif (!preg_match('/^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/D', $value)) {
                return gettext('Use 24-hour times such as 02:30.');
            }
            $model->$field = $value;
        }
        if ((string)$model->windowstart === (string)$model->windowend || count($model->performValidation()) !== 0) {
            return gettext('Choose different start and end times for the maintenance window.');
        }
        $model->serializeToConfig();
        Config::getInstance()->save();
        return null;
    }

    private function run(string $action): array
    {
        $model = new General();
        $command = "netdataagent " . ($action === 'schedule' ? 'status' : $action);
        $settings = in_array($action, ['install', 'repair', 'apply'], true);
        $enabled = $this->request->getPost('enabled');
        $port = $this->request->getPost('port');
        if ($settings && ($action === 'apply' || $enabled !== null || $port !== null)) {
            if (!is_string($port) || !is_string($enabled)) {
                return ['message' => gettext('Missing settings.')];
            }
            $model->enabled = $enabled;
            $model->port = $port;
        } else {
            $enabled = (string)$model->enabled;
            $port = (string)$model->port;
        }
        if ($settings) {
            if (
                !in_array($enabled, ['0', '1'], true) ||
                !preg_match('/^[1-9][0-9]{3,4}$/D', $port) ||
                (int)$port < 1024 || (int)$port > 65535 ||
                count($model->performValidation()) !== 0
            ) {
                return ['message' => gettext('Choose a valid startup setting and a port from 1024 to 65535.')];
            }
            $command .= " $enabled $port";
        }
        $reply = json_decode((new Backend())->configdRun($command), true);
        if (!is_array($reply) || !isset($reply['state'])) {
            return ['message' => gettext('No response from configd. Refresh before retrying.')];
        }
        if ($reply['state'] === 'blocked') {
            return $reply;
        }
        if ($settings && $reply['state'] === 'installed') {
            $model->serializeToConfig();
            Config::getInstance()->save();
        }
        $schedule = new Schedule();
        if ($action === 'schedule') {
            $error = $this->saveSchedule($schedule);
            if ($error !== null) {
                return ['message' => $error];
            }
        }
        if (!in_array($action, ['status', 'check', 'update'], true)) {
            // Include the complete update summary after service and schedule changes.
            return $this->run('status');
        }
        if (isset($reply['updates']['available'])) {
            // Keep the version map an object even when no upgrades are available.
            $reply['updates']['available'] = (object)$reply['updates']['available'];
        }
        $reply['saved'] = ['enabled' => $enabled, 'port' => $port];
        foreach (self::SCHEDULE_FIELDS as $field) {
            $reply['schedule'][$field] = (string)$schedule->$field;
        }
        $reply['timezone'] = date_default_timezone_get();
        return $reply;
    }

    public function statusAction()
    {
        return $this->run('status');
    }

    public function manageAction()
    {
        $action = $this->request->getPost('action');
        if (
            !$this->request->isPost() ||
            !in_array($action, [
                'install', 'repair', 'apply', 'start', 'stop', 'restart', 'remove', 'schedule', 'check', 'update'
            ], true)
        ) {
            return ['message' => gettext('Invalid operation.')];
        }
        if ($action === 'update' && $this->request->getPost('confirm') !== '1') {
            return ['message' => gettext('Confirm the immediate update first.')];
        }
        return $this->run($action);
    }
}
