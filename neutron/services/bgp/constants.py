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

import enum

from neutron_lib import constants as n_lib_const

OVN_BGP_CHASSIS_INDEX_KEY = 'bgp-chassis-index'

LRP_CHASSIS_TO_MAIN_ROUTER = 1
LRP_MAIN_ROUTER_TO_CHASSIS = 2
LRP_CHASSIS_ROUTER_TO_CHASSIS_SWITCH = 3

BGP_ROUTER_REDISTRIBUTE = 'connected-as-host,nat'

CHASSIS_PEER_CONNECTIONS = 'bgp-peer-connections'

BGP_CHASSIS_NETWORK_NAME = 'bgp-chassis-network-name'
BGP_CHASSIS_LRP_MAC = 'bgp-chassis-lrp-mac'

AGENT_BGP_PEER_BRIDGES = 'bgp-peer-bridges'

AGENT_BGP_EXT_NAME = 'ovn-bgp'

BGP_BRIDGE_NIC_TYPES = ('', 'system')

BGP_PORT_NUMBER = 179

BGP_LRP_TO_CHASSIS = 'bgp-lrp-to-chassis-router'
BGP_LRP_TO_NEUTRON = 'bgp-lrp-to-neutron'

#BGP_ROUTER_REDISTRIBUTE = 'connected-as-host,nat'
BGP_ROUTER_REDISTRIBUTE = 'nat'

PROVIDER_NETWORK_TYPES = [n_lib_const.TYPE_FLAT, n_lib_const.TYPE_VLAN]

RELATED_RESOURCE_TAG = 'bgp-related-resource-uuid'


class BGPReconcilerResource(enum.Enum):
    CHASSIS_PEER_CONNECTIONS = 'chassis-peers'
    PROVIDER_SWITCH = 'provider-switch'
    GATEWAY_IP_ROUTE = 'gateway-ip-route'

    def __str__(self):
        return self.value
