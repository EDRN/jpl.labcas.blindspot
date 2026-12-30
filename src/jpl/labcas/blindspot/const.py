# encoding: utf-8

'''🦮 JPL LabCAS BlindSpot: constants.'''

import uuid


DEFAULT_SOLR_URL    = 'https://localhost:8984/solr/'
PROTOCOL_RDF_SOURCE = 'https://edrn.jpl.nasa.gov/cancerdataexpo/rdf-data/protocols/@@rdf'
DMCC_TOKEN_API      = 'https://www.compass.fhcrc.org/edrnauthapi/auth/token'
DMCC_IMAGE_EVENTS   = 'https://www.compass.fhcrc.org/edrnrestws/Data/GetAllImageEvents'
DEFAULT_PROTOCOL    = 430  # 430 is for Prostate MRI
LTP2_PROTOCOL       = 354  # 354 is for LTP2 (section 3.5.1)
BLINDED_DATE        = '19600101'
DEFAULT_TOKEN_ID    = '59502649ee224c2fa58362d336e4c92c'
LABCAS_DATA_PREFIX  = '/labcas-data'

# UUIDs

LABCAS_UUID_NAMESPACE = uuid.UUID('e13ffc7c-b027-48a9-9f4d-b49c19d30b79')
DICOM_SOP_INSTANCE_NS = uuid.uuid5(LABCAS_UUID_NAMESPACE, 'edrn:labcas:instance')
DICOM_SERIES_NS = uuid.uuid5(LABCAS_UUID_NAMESPACE, 'edrn:labcas:series-instance')
DICOM_STUDY_NS = uuid.uuid5(LABCAS_UUID_NAMESPACE, 'edrn:labcas:study-instance')
DICOM_FRAME_OF_REFERENCE_NS = uuid.uuid5(LABCAS_UUID_NAMESPACE, 'edrn:labcas:frame-of-reference')
DICOM_SOP_CLASS_NS = uuid.uuid5(LABCAS_UUID_NAMESPACE, 'edrn:labcas:sop-class')
# Single namespace for Interim (section 2.4) UID regeneration. One namespace keeps
# referential integrity: a referencing attribute does not say which UID type it points to.
DICOM_UID_NS = uuid.uuid5(LABCAS_UUID_NAMESPACE, 'edrn:labcas:uid')

# OIDs

UUID_OID_PREFIX = '2.25'
CT_SOP_CLASS_UID = '1.2.840.10008.5.1.4.1.1.2'
PT_SOP_CLASS_UID = '1.2.840.10008.5.1.4.1.1.128'
SECONDARY_CAPTURE_SOP_CLASS_UID = '1.2.840.10008.5.1.4.1.1.7'

# File Meta Information identifying Blindspot as the de-identifying application
# (PS3.15 section E.1.1). The class UID must never change between releases; the
# release is carried separately in Implementation Version Name (0002,0013).
IMPLEMENTATION_CLASS_UID = (
    f'{UUID_OID_PREFIX}.'
    f'{uuid.uuid5(LABCAS_UUID_NAMESPACE, "edrn:labcas:blindspot:implementation-class").int}'
)
SOURCE_AE_TITLE = 'BLINDSPOT'
