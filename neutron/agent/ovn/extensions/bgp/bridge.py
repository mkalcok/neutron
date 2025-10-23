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

import psutil
import socket
import threading

import netaddr
from oslo_log import log

from neutron.agent.common import ovs_lib
from neutron.agent.linux import ip_lib
from neutron.agent.ovn.extensions.bgp import exceptions as exc
from neutron.common.ovn import constants as ovn_const
from neutron.services.bgp import constants

LOG = log.getLogger(__name__)


def get_bgp_protocol_port_number():
    try:
        # Get it from the operating system first
        return socket.getservbyname('bgp', 'tcp')
    except OSError:
        # If not found, use the default port number
        return constants.BGP_PORT_NUMBER


def _find_bgp_connections(source_ip_list):
    """Find all remote peer IPs connected to a specific local source IP.

    returns a list of tuples of strings (source_ip_cidr, peer_ip)
    """
    found_peers = set()

    source_ip_dict = {str(ip.ip): ip for ip in source_ip_list}

    bgp_port_number = get_bgp_protocol_port_number()

    all_connections = psutil.net_connections(kind='tcp')
    for conn in all_connections:
        # Established connection with our monitored source IP and either source
        # or destination port is BGP port
        if (conn.laddr and conn.status == psutil.CONN_ESTABLISHED and
                conn.laddr.ip in source_ip_dict and
                conn.raddr and bgp_port_number in [
                    conn.raddr.port, conn.laddr.port]):
            found_peers.add(
                (str(source_ip_dict[conn.laddr.ip]), conn.raddr.ip))

    LOG.debug("Found BGP connection peers: %s", found_peers)
    return list(found_peers)


class Bridge:
    def __init__(self, bgp_agent_api, name):
        self.bgp_agent_api = bgp_agent_api
        self.name = name
        self.ovs_bridge = ovs_lib.OVSBridge(name)

    @property
    def ovs_idl(self):
        return self.bgp_agent_api.agent_api.ovs_idl

    @property
    def sb_idl(self):
        return self.bgp_agent_api.agent_api.sb_idl


class BGPChassisBridge(Bridge):
    """BGP Bridge

    The BGP bridge is the provider bridge that connects a chassis to a BGP
    physical interface connected to a BGP peer, typically a leaf switch.
    """
    def __init__(self, bgp_agent_api, name):
        super().__init__(bgp_agent_api, name)
        self.stop_bgp_discovery_event = threading.Event()
        self.bgp_discovery_thread = None
        self.lrp_mac = self._get_lrp_mac()
        self.patch_port_ofport = self._get_bridge_patch_port_ofport()

    def __str__(self):
        return f"BGPChassisBridge(name={self.name})"

    __repr__ = __str__

    @property
    def exists(self):
        return self.ovs_bridge.bridge_exists(self.name)

    @property
    def ips(self):
        return [netaddr.IPNetwork(ip['cidr'])
                for ip in ip_lib.get_devices_with_ip(
                    namespace=None, name=self.name)]

    def bridge_ifaces(self):
        ifaces = self.ovs_bridge.get_iface_name_list()
        if not ifaces:
            return []
        return self.ovs_idl.db_list(
            'Interface', ifaces, if_exists=True).execute(check_error=True)

    def _get_lrp_mac(self):
        ext_ids = {constants.BGP_CHASSIS_NETWORK_NAME: self.name}
        port_bindings = self.sb_idl.db_find_rows(
            'Port_Binding',
            ('type', '=', ovn_const.PB_TYPE_L3GATEWAY),
            ('external_ids', '=', ext_ids)).execute(
                check_error=True)
        for pb in port_bindings:
            if (pb.external_ids.get(
                    constants.BGP_CHASSIS_NETWORK_NAME) == self.name):
                return pb.mac[0].split(' ', 1)[0]

        return None

    def _get_bridge_ofports_per_type(self, type):
        return [
            iface['ofport'] for iface in self.bridge_ifaces()
            if iface['type'] == type]

    def _get_bridge_patch_port_ofport(self):
        patch_ports_ofports = self._get_bridge_ofports_per_type('patch')
        if len(patch_ports_ofports) != 1:
            return None
        return patch_ports_ofports[0]

    def discover_bgp_peer_in_thread(self):
        """Spawn a thread to discover the BGP peer IP"""
        self.bgp_discovery_thread = threading.Thread(
            target=self._discover_bgp_peer,
            name=f"BGP-Peer-Discovery-{self.name}"
        )
        self.bgp_discovery_thread.daemon = True
        self.bgp_discovery_thread.start()

    def stop_bgp_peer_discovery_thread(self):
        self.stop_bgp_discovery_event.set()
        if self.bgp_discovery_thread:
            self.bgp_discovery_thread.join()
            self.bgp_discovery_thread = None

    def _discover_bgp_peer(self):
        """Poll until BGP peer connection is found, then signal and exit"""
        LOG.debug("BGP peer discovery polling started for bridge %s",
                  self.name)

        while not self.stop_bgp_discovery_event.is_set():
            if not self.exists:
                LOG.debug("Bridge %s no longer exists, stopping peer "
                          "discovery", self.name)
                return

            try:
                peer_connection = self.get_chassis_peer_connections_str()
            except exc.NoBGPConnectionException:
                pass
            else:
                LOG.info("Discovered BGP peer for bridge %s: %s",
                         self.name, peer_connection)

                # Update chassis external IDs with peer connection
                # This must happen BEFORE signaling, as it triggers the
                # creation of logical switches and patch ports by OVN
                # controller
                try:
                    self.bgp_agent_api.add_chassis_peer_connections(
                        peer_connection)
                    LOG.debug("Updated chassis peer connections for bridge %s",
                              self.name)
                except Exception as e:
                    LOG.error("Failed to update chassis peer connections for "
                             "bridge %s: %s", self.name, e)

                # This stops the thread
                return

            self.stop_bgp_discovery_event.wait(1.0)

        LOG.debug("BGP peer discovery stopped for bridge %s", self.name)

    def get_bgp_connection_tuple(self):
        found_peers = _find_bgp_connections(self.ips)

        peer_connections = None
        if len(found_peers) > 1:
            LOG.info("Found multiple connections from BGP bridge %s, "
                     "preferring IPv4", self.name)
            peer_connections = [conn for conn in found_peers
                                if netaddr.IPAddress(conn[0]).version == 4]
        elif len(found_peers) == 0:
            LOG.warning("No connections found from BGP bridge %s", self.name)
        else:
            peer_connections = found_peers[0]

        if peer_connections:
            return peer_connections
        raise exc.NoBGPConnectionException(
            f"No BGP connection found for {self.name}")

    def get_chassis_peer_connections_str(self):
        peer_connections = self.get_bgp_connection_tuple()
        return f'{self.name};{peer_connections[0]};{peer_connections[1]}'

    def configure_flows(self):
        # TODO(jlibosva) Implement flows configuration
        pass
