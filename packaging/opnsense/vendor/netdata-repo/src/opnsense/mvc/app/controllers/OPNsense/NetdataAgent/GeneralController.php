<?php
// SPDX-License-Identifier: GPL-3.0-or-later

namespace OPNsense\NetdataAgent;

class GeneralController extends \OPNsense\Base\IndexController
{
    public function indexAction()
    {
        $this->view->pick('OPNsense/NetdataAgent/general');
    }
}
