# Copyright 2025 Red Hat, Inc.
# All Rights Reserved.
#
#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

import typing

from oslo_log import log
from ovsdbapp.backend.ovs_idl import event as row_event

from neutron.common.ovn import constants as ovn_const
from neutron.services.bgp import constants

LOG = log.getLogger(__name__)


_event_to_action = {
    row_event.RowEvent.ROW_CREATE: 'reconcile',
    row_event.RowEvent.ROW_UPDATE: 'reconcile',
    row_event.RowEvent.ROW_DELETE: 'delete',
}


class BGPEvent(row_event.RowEvent):
    TABLE = 'Chassis'

    def __init__(self, reconciler):
        super().__init__(self.EVENTS, self.TABLE, None)
        self.reconciler = reconciler

    @property
    def event_name(self):
        return self.__class__.__name__


class BGPResourceEvent(BGPEvent):
    RESOURCE: typing.ClassVar[
        constants.BGPReconcilerResource | None] = None

    def run(self, event, row, old):
        self.reconciler.reconcile(_event_to_action[event], self.RESOURCE, row)


class BGPChassisPeerConnectionsUpdateEvent(BGPResourceEvent):
    """Event for chassis peer connections updates.

    This event is triggered only if bgp-peer-connections are changed.
    """
    EVENTS = (BGPEvent.ROW_UPDATE,)
    RESOURCE = constants.BGPReconcilerResource.CHASSIS_PEER_CONNECTIONS

    def match_fn(self, event, row, old):
        if not super().match_fn(event, row, old):
            return False
        if not hasattr(old, 'external_ids'):
            return False
        current_bgp_peer_connections = row.external_ids.get(
            constants.CHASSIS_PEER_CONNECTIONS)
        old_bgp_peer_connections = old.external_ids.get(
            constants.CHASSIS_PEER_CONNECTIONS)

        return current_bgp_peer_connections != old_bgp_peer_connections


class ProviderSwitchCreatedEvent(BGPResourceEvent):
    TABLE = 'Logical_Switch'
    EVENTS = (BGPEvent.ROW_CREATE,)
    RESOURCE = constants.BGPReconcilerResource.PROVIDER_SWITCH

    def match_fn(self, event, row, old):
        if not super().match_fn(event, row, old):
            return False
        net_type = row.external_ids.get(
            ovn_const.OVN_NETTYPE_EXT_ID_KEY)
        return net_type in constants.PROVIDER_NETWORK_TYPES


class ProviderSwitchDeletedEvent(BGPResourceEvent):
    TABLE = 'Logical_Switch'
    EVENTS = (BGPEvent.ROW_DELETE,)
    RESOURCE = constants.BGPReconcilerResource.PROVIDER_SWITCH

    def match_fn(self, event, row, old):
        if not super().match_fn(event, row, old):
            return False
        net_type = row.external_ids.get(
            ovn_const.OVN_NETTYPE_EXT_ID_KEY)
        return net_type in constants.PROVIDER_NETWORK_TYPES


class GatewayIPRouteEvent(BGPResourceEvent):
    TABLE = 'Logical_Router_Static_Route'
    EVENTS = (BGPEvent.ROW_CREATE,)
    RESOURCE = constants.BGPReconcilerResource.GATEWAY_IP_ROUTE

    def match_fn(self, event, row, old):
        if not super().match_fn(event, row, old):
            return False
        if ovn_const.OVN_SUBNET_EXT_ID_KEY not in row.external_ids:
            return False
        return row.external_ids.get(
            ovn_const.OVN_ROUTER_IS_EXT_GW, '').lower() == 'true'
