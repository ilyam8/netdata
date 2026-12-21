#!/usr/local/bin/php
<?php

// SPDX-License-Identifier: GPL-3.0-or-later
// Firmware regenerates repository files outside the GUI, including during boot.
passthru('/usr/local/bin/python3 -I /usr/local/opnsense/scripts/netdataagent/manage.py refresh', $status);
exit($status);
