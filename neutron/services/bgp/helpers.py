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

import netaddr
from oslo_log import log
from neutron_lib import context
from neutron_lib.plugins import directory
from ovsdbapp.backend.ovs_idl import rowview

from neutron.common.ovn import constants as ovn_const
from neutron.conf.services import bgp as bgp_config
from neutron.services.bgp import constants
from neutron.services.bgp import exceptions

LOG = log.getLogger(__name__)


class Router:
    MAC_BYTES = 6

    def __init__(self, mac_prefix):
        remaining_bytes = self.MAC_BYTES - len(mac_prefix.split(':'))
        self.mac_prefix = mac_prefix
        self.max_mac_index = self.calculate_max_mac_generated(remaining_bytes)
        self.remaining_bytes = remaining_bytes

    @staticmethod
    def calculate_max_mac_generated(remaining_bytes):
        """Calculate how many MAC address can be generated

        This means depending on how many bytes are left after the MAC prefix,
        we can generate 255^n MAC addresses, where n is the number of bytes
        left.

        For example if a mac prefix is 00:00 - it uses 2 bytes, and MAC address
        is stored in 6 bytes. That gives us 4 bytes left and hence
        255^4 MAC addresses.
        """
        return 255 ** remaining_bytes - 1


class LrpMacManager:
    def __init__(self):
        self.known_routers = {}

    @classmethod
    def get_instance(cls):
        if not hasattr(cls, "_instance"):
            cls._instance = cls()
        return cls._instance

    def register_router(self, router_name, mac_prefix):
        LOG.debug("Registering router %s with mac prefix %s",
                  router_name, mac_prefix)
        self.known_routers[router_name] = Router(mac_prefix)

    def get_mac_address(self, router_name, index):
        try:
            router = self.known_routers[router_name]
        except KeyError:
            raise RuntimeError(f"Router {router_name} not registered")

        if index < 0 or index > router.max_mac_index:
            raise ValueError(
                f"Index {index} is out of range, maximum is "
                f"{router.max_mac_index}")

        # generates the hex string based on the remaining bytes
        # example: if remaining bytes is 3, and index is 100 will be 000064
        # because 100 in dec is 64 in hex + 4 zeros to make it 3 bytes
        hex_str = f"{index:0{router.remaining_bytes * 2}x}"

        # inserts colons between the hex bytes
        # example: 000064 will be 00:00:64
        hex_bytes = ':'.join(hex_str[i:i+2] for i in range(0, len(hex_str), 2))

        # combines the mac prefix and the hex bytes into a valid mac address
        # example: {00:00:00}:{00:00:64} is prefix + hex bytes
        result = f'{router.mac_prefix}:{hex_bytes}'

        try:
            netaddr.EUI(result, version=48)
        except netaddr.core.AddrFormatError:
            raise ValueError(f"Invalid generated MAC address: {result}")

        return result


def get_all_chassis(sb_ovn):
    chassis = sb_ovn.db_find_rows('Chassis').execute(check_error=True)
    return chassis


def get_chassis_bgp_peer_mapping(chassis):
    bgp_peer_mapping = {}
    try:
        peer_connections = chassis.external_ids[
            constants.CHASSIS_PEER_CONNECTIONS]
    except KeyError:
        LOG.warning("Chassis %s has no BGP connection", chassis.name)
        return bgp_peer_mapping

    if not peer_connections:
        LOG.warning("Chassis %s has empty BGP connection", chassis.name)
        return bgp_peer_mapping

    for connection in peer_connections.split(','):
        try:
            network_name, source_ip, peer_ip = connection.split(';', 3)
        except ValueError:
            LOG.warning("Invalid BGP peer mapping %s for chassis %s",
                        connection, chassis.name)
            continue

        try:
            netaddr.IPNetwork(source_ip)
            netaddr.IPAddress(peer_ip)
        except netaddr.core.AddrFormatError:
            LOG.warning("Invalid BGP peer mapping %s for chassis %s",
                        connection, chassis.name)
            continue
        bgp_peer_mapping[network_name] = (source_ip, peer_ip)

    return bgp_peer_mapping


class InternalIpManager:
    """This is only temporary workaround until IPv6 LLAs can be used."""

    IP_BASE = 169.254

    @classmethod
    def get_ip(cls, chassis_index, port_index):
        try:
            ip = netaddr.IPAddress(
                f"{cls.IP_BASE}.{chassis_index}.{port_index}")
        except netaddr.core.AddrFormatError:
            raise ValueError(
                f"Invalid IP address: "
                f"{cls.IP_BASE}.{chassis_index}.{port_index}")
        return str(ip)

    @classmethod
    def get_ip_cidr(cls, chassis_index, port_index):
        try:
            network = netaddr.IPNetwork(
                f"{cls.get_ip(chassis_index, port_index)}/30")
        except netaddr.core.AddrFormatError:
            raise ValueError(
                f"Invalid IP address: "
                f"{cls.get_ip(chassis_index, port_index)}/30")
        return str(network)


def get_provider_interconnect_switch_name(provider_switch_name):
    return f'bgp-ls-interconnect-{provider_switch_name}'


def get_subnet(subnet_id):
    return directory.get_plugin().get_subnet(
        context.get_admin_context(),
        subnet_id)


def get_network_prefixlen(net):
    return netaddr.IPNetwork(net).prefixlen


def get_gw_ip(subnet):
    return (f"{subnet['gateway_ip']}/"
            f"{get_network_prefixlen(subnet['cidr'])}")


# Naming helper functions
def get_lrp_name(from_name, to_name):
    return f'bgp-lrp-{from_name}-to-{to_name}'


def get_lsp_name(from_name, to_name):
    return f'bgp-lsp-{from_name}-to-{to_name}'


def get_lsp_localnet_name(switch_name):
    return f'bgp-lsp-{switch_name}-localnet'


def get_hcg_name(hostname):
    return f'bgp-hcg-{hostname}'


def get_chassis_router_name(hostname):
    return f'bgp-lr-{hostname}'


def get_neutron_network_id(switch_name):
    return switch_name.split('neutron-', 1)[1]


# Router filtering helpers
def _get_lrps_by_external_id(router, external_id):
    return [lrp for lrp in router.ports
            if hasattr(lrp, 'external_ids') and
            external_id in lrp.external_ids]


def lrps_to_chassis_routers(router):
    return _get_lrps_by_external_id(router, constants.BGP_LRP_TO_CHASSIS)


def lrps_to_neutron(router):
    return _get_lrps_by_external_id(router, constants.BGP_LRP_TO_NEUTRON)


# IDL-dependent helpers
def get_lrp_peer_ip(idl, lrp):
    ip = idl.lookup('Logical_Router_Port', lrp.peer[0]).networks[0]
    return ip.split('/')[0]


def get_main_router(idl):
    return idl.lookup('Logical_Router', bgp_config.get_main_router_name())


def get_all_provider_switches(idl):
    return [
        rowview.RowView(s)
        for s in idl.tables['Logical_Switch'].rows.values()
        if s.external_ids.get(
            ovn_const.OVN_NETTYPE_EXT_ID_KEY) in
            constants.PROVIDER_NETWORK_TYPES]


def get_chassis_index(chassis):
    try:
        return int(chassis.external_ids[constants.OVN_BGP_CHASSIS_INDEX_KEY])
    except (KeyError, ValueError):
        msg = (f"Chassis {chassis.name} has no index, cannot create "
               "chassis resources")
        LOG.error(msg)
        # TODO(jlibosva): Use resource types for custom exceptions
        raise exceptions.ReconcileError(msg)


def get_gw_ips(switch):
    provider_subnets = directory.get_plugin().get_subnets(
        context.get_admin_context(),
        filters={
            'network_id': get_neutron_network_id(switch.name)
        },
    )
    if provider_subnets:
        return [
            get_gw_ip(subnet)
            for subnet in provider_subnets]
    else:
        LOG.warning(f"No provider subnets found for switch "
                    f"{switch.name}, skipping")
        return []
