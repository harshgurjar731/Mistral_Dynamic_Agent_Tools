-- =====================================================================================
-- Customer & Order Management (O2C component 1) – consolidated database DDL, happy flow
-- Seller (fictional): Aurevo Flow Technologies Pvt. Ltd., company code IN01
-- Target: PostgreSQL 13 or later
-- Creates 11 schemas (one per application, the six ERP modules share schema "erp")
-- and all 92 tables from CustomerOrderMgmt_System_Database_Schemas.zip.
--
-- Run:   psql -d <your_database> -v ON_ERROR_STOP=1 -f CustomerOrderMgmt_All_Tables.sql
--
-- Order of execution:  1) schemas  2) tables (PK, UNIQUE, NOT NULL)  3) foreign keys
--                      4) table / column comments  5) verification query
-- Safe to run again: existing tables and their data are kept, missing tables are created,
-- and foreign keys are re-created. Existing tables are not altered to match this file.
-- Foreign keys are added at the end with ALTER TABLE, so table order does not matter.
-- Cross-system references between different applications are listed in section 6 and
-- are NOT enforced, the integration layer keeps them in sync (int_key_mapping).
-- All structures are synthetic and fictional.
-- =====================================================================================

-- Optional reset (uncomment to drop everything and start again):

-- DROP SCHEMA IF EXISTS crm CASCADE;
-- DROP SCHEMA IF EXISTS service_desk CASCADE;
-- DROP SCHEMA IF EXISTS cpq CASCADE;
-- DROP SCHEMA IF EXISTS clm CASCADE;
-- DROP SCHEMA IF EXISTS mdg CASCADE;
-- DROP SCHEMA IF EXISTS compliance CASCADE;
-- DROP SCHEMA IF EXISTS erp CASCADE;
-- DROP SCHEMA IF EXISTS idp CASCADE;
-- DROP SCHEMA IF EXISTS integration CASCADE;
-- DROP SCHEMA IF EXISTS oms CASCADE;
-- DROP SCHEMA IF EXISTS dms CASCADE;

BEGIN;

-- =============================== 1. SCHEMAS ===============================
CREATE SCHEMA IF NOT EXISTS crm;
COMMENT ON SCHEMA crm IS 'SYS01 CRM – Sales & Account Management';
CREATE SCHEMA IF NOT EXISTS service_desk;
COMMENT ON SCHEMA service_desk IS 'SYS02 Customer Service Desk – shared mailbox & cases';
CREATE SCHEMA IF NOT EXISTS cpq;
COMMENT ON SCHEMA cpq IS 'SYS03 CPQ – quotations';
CREATE SCHEMA IF NOT EXISTS clm;
COMMENT ON SCHEMA clm IS 'SYS04 CLM – contracts';
CREATE SCHEMA IF NOT EXISTS mdg;
COMMENT ON SCHEMA mdg IS 'SYS05 MDG – customer change requests (maker-checker)';
CREATE SCHEMA IF NOT EXISTS compliance;
COMMENT ON SCHEMA compliance IS 'SYS06 Sanctions screening & third-party verification';
CREATE SCHEMA IF NOT EXISTS erp;
COMMENT ON SCHEMA erp IS 'ERP – SYS07 customer master, SYS08 material master, SYS09 pricing & contracts, SYS10 credit, SYS14 sales orders, SYS15 ATP';
CREATE SCHEMA IF NOT EXISTS idp;
COMMENT ON SCHEMA idp IS 'SYS11 IDP – document capture & extraction';
CREATE SCHEMA IF NOT EXISTS integration;
COMMENT ON SCHEMA integration IS 'SYS12 EDI/B2B gateway & middleware';
CREATE SCHEMA IF NOT EXISTS oms;
COMMENT ON SCHEMA oms IS 'SYS13 OMS – order intake, validation, acknowledgement';
CREATE SCHEMA IF NOT EXISTS dms;
COMMENT ON SCHEMA dms IS 'SYS16 DMS – document repository';

-- =============================== 2. TABLES ================================

-- ---------------------------------------------------------------
-- SYS01 CRM – Sales & Account Management   (schema: crm)
-- ---------------------------------------------------------------

-- Database: crm_db  (CRM – Sales & Account Management)

-- Prospect / customer account (one per legal entity)
CREATE TABLE IF NOT EXISTS crm.crm_account (
    account_id VARCHAR(20) NOT NULL,
    account_name VARCHAR(150) NOT NULL,
    trade_name VARCHAR(100),
    constitution VARCHAR(60),
    cin CHAR(21) UNIQUE,
    pan CHAR(10) NOT NULL,
    gstin_registered_office CHAR(15),
    industry VARCHAR(120),
    website VARCHAR(120),
    registered_address VARCHAR(250) NOT NULL,
    state_code CHAR(2) NOT NULL,
    account_owner VARCHAR(80) NOT NULL,
    company_code CHAR(4) NOT NULL,
    sales_org CHAR(4) NOT NULL,
    distribution_channel CHAR(2) NOT NULL,
    division CHAR(2) NOT NULL,
    preferred_order_channel VARCHAR(20) NOT NULL,
    account_status VARCHAR(20) NOT NULL,
    erp_bp_number VARCHAR(10),
    created_at TIMESTAMP NOT NULL,
    CONSTRAINT pk_crm_account PRIMARY KEY (account_id)
);

-- Customer contact persons
CREATE TABLE IF NOT EXISTS crm.crm_contact (
    contact_id VARCHAR(20) NOT NULL,
    account_id VARCHAR(20) NOT NULL,
    contact_function VARCHAR(30) NOT NULL,
    full_name VARCHAR(80) NOT NULL,
    designation VARCHAR(80),
    email VARCHAR(120) NOT NULL,
    phone VARCHAR(25),
    is_order_contact BOOLEAN NOT NULL,
    CONSTRAINT pk_crm_contact PRIMARY KEY (contact_id)
);

-- Sales opportunity behind the new account
CREATE TABLE IF NOT EXISTS crm.crm_opportunity (
    opportunity_id VARCHAR(20) NOT NULL,
    account_id VARCHAR(20) NOT NULL,
    expected_annual_value DECIMAL(15,2),
    products_of_interest VARCHAR(250),
    quotation_no VARCHAR(20),
    contract_no VARCHAR(20),
    stage VARCHAR(20) NOT NULL,
    owner VARCHAR(80) NOT NULL,
    CONSTRAINT pk_crm_opportunity PRIMARY KEY (opportunity_id)
);

-- Customer set-up request raised by Sales for the master-data team
CREATE TABLE IF NOT EXISTS crm.crm_customer_setup_request (
    request_no VARCHAR(20) NOT NULL,
    account_id VARCHAR(20) NOT NULL,
    opportunity_id VARCHAR(20),
    request_type VARCHAR(20) NOT NULL,
    request_date DATE NOT NULL,
    requested_by VARCHAR(80) NOT NULL,
    requester_email VARCHAR(120) NOT NULL,
    requested_payment_terms VARCHAR(4),
    requested_incoterms VARCHAR(60),
    requested_credit_limit DECIMAL(15,2),
    commercial_basis VARCHAR(150),
    status VARCHAR(20) NOT NULL,
    mdg_cr_no VARCHAR(20),
    CONSTRAINT pk_crm_customer_setup_request PRIMARY KEY (request_no)
);

-- Partner roles requested in the set-up request
CREATE TABLE IF NOT EXISTS crm.crm_setup_request_partner (
    request_no VARCHAR(20) NOT NULL,
    partner_role VARCHAR(10) NOT NULL,
    party_name VARCHAR(150) NOT NULL,
    address VARCHAR(250) NOT NULL,
    gstin CHAR(15),
    CONSTRAINT pk_crm_setup_request_partner PRIMARY KEY (request_no, partner_role)
);

-- Checklist of account-opening documents attached to the request
CREATE TABLE IF NOT EXISTS crm.crm_setup_request_document (
    request_no VARCHAR(20) NOT NULL,
    doc_seq INTEGER NOT NULL,
    document_type VARCHAR(40) NOT NULL,
    file_name VARCHAR(200) NOT NULL,
    received_date DATE NOT NULL,
    dms_document_id VARCHAR(20),
    CONSTRAINT pk_crm_setup_request_document PRIMARY KEY (request_no, doc_seq)
);

-- Customer interactions (onboarding email, order acknowledgement)
CREATE TABLE IF NOT EXISTS crm.crm_activity (
    activity_id VARCHAR(20) NOT NULL,
    account_id VARCHAR(20) NOT NULL,
    activity_type VARCHAR(30) NOT NULL,
    direction VARCHAR(8) NOT NULL,
    subject VARCHAR(200) NOT NULL,
    activity_ts TIMESTAMP NOT NULL,
    related_reference VARCHAR(40),
    CONSTRAINT pk_crm_activity PRIMARY KEY (activity_id)
);

-- ---------------------------------------------------------------
-- SYS02 Customer Service Desk – Shared Mailbox & Case Management   (schema: service_desk)
-- ---------------------------------------------------------------

-- Database: csd_db  (Customer Service Desk – Shared Mailbox & Case Management)

-- Monitored shared mailboxes
CREATE TABLE IF NOT EXISTS service_desk.csd_mailbox (
    mailbox_id VARCHAR(10) NOT NULL,
    email_address VARCHAR(120) UNIQUE,
    purpose VARCHAR(60) NOT NULL,
    owning_team VARCHAR(60) NOT NULL,
    CONSTRAINT pk_csd_mailbox PRIMARY KEY (mailbox_id)
);

-- Inbound customer emails
CREATE TABLE IF NOT EXISTS service_desk.csd_inbound_message (
    message_id VARCHAR(200) NOT NULL,
    mailbox_id VARCHAR(10) NOT NULL,
    from_name VARCHAR(80),
    from_address VARCHAR(120) NOT NULL,
    to_address VARCHAR(250) NOT NULL,
    cc_address VARCHAR(250),
    subject VARCHAR(250) NOT NULL,
    received_at TIMESTAMP NOT NULL,
    body_text TEXT,
    attachment_count INTEGER NOT NULL,
    classification VARCHAR(30) NOT NULL,
    case_id VARCHAR(20),
    CONSTRAINT pk_csd_inbound_message PRIMARY KEY (message_id)
);

-- Email attachments
CREATE TABLE IF NOT EXISTS service_desk.csd_message_attachment (
    attachment_id VARCHAR(20) NOT NULL,
    message_id VARCHAR(200) NOT NULL,
    file_name VARCHAR(200) NOT NULL,
    mime_type VARCHAR(60) NOT NULL,
    size_bytes INTEGER,
    sha256 CHAR(64),
    dms_document_id VARCHAR(20),
    CONSTRAINT pk_csd_message_attachment PRIMARY KEY (attachment_id)
);

-- Service case per onboarding pack or purchase order
CREATE TABLE IF NOT EXISTS service_desk.csd_case (
    case_id VARCHAR(20) NOT NULL,
    case_type VARCHAR(30) NOT NULL,
    customer_name VARCHAR(150) NOT NULL,
    crm_account_id VARCHAR(20),
    business_reference VARCHAR(40) NOT NULL,
    opened_at TIMESTAMP NOT NULL,
    sla_due_at TIMESTAMP,
    assigned_team VARCHAR(40) NOT NULL,
    status VARCHAR(20) NOT NULL,
    closed_at TIMESTAMP,
    CONSTRAINT pk_csd_case PRIMARY KEY (case_id)
);

-- Case history
CREATE TABLE IF NOT EXISTS service_desk.csd_case_event (
    event_id VARCHAR(20) NOT NULL,
    case_id VARCHAR(20) NOT NULL,
    event_ts TIMESTAMP NOT NULL,
    event_type VARCHAR(40) NOT NULL,
    performed_by VARCHAR(80) NOT NULL,
    CONSTRAINT pk_csd_case_event PRIMARY KEY (event_id)
);

-- Outbound acknowledgement emails
CREATE TABLE IF NOT EXISTS service_desk.csd_outbound_message (
    out_message_id VARCHAR(200) NOT NULL,
    case_id VARCHAR(20) NOT NULL,
    to_address VARCHAR(250) NOT NULL,
    subject VARCHAR(250) NOT NULL,
    sent_at TIMESTAMP NOT NULL,
    attachment_file VARCHAR(200),
    erp_so_number VARCHAR(10),
    CONSTRAINT pk_csd_outbound_message PRIMARY KEY (out_message_id)
);

-- ---------------------------------------------------------------
-- SYS03 CPQ – Configure, Price, Quote   (schema: cpq)
-- ---------------------------------------------------------------

-- Database: cpq_db  (CPQ – Configure, Price, Quote)

-- Quotation header
CREATE TABLE IF NOT EXISTS cpq.cpq_quote (
    quote_no VARCHAR(20) NOT NULL,
    quote_date DATE NOT NULL,
    valid_until DATE NOT NULL,
    opportunity_id VARCHAR(20),
    customer_name VARCHAR(150) NOT NULL,
    customer_gstin CHAR(15),
    attention_contact VARCHAR(80),
    sales_contact VARCHAR(80) NOT NULL,
    currency CHAR(3) NOT NULL,
    discount_pct DECIMAL(5,2) NOT NULL,
    payment_terms VARCHAR(4) NOT NULL,
    incoterms_text VARCHAR(80) NOT NULL,
    lead_time_text VARCHAR(150),
    total_net DECIMAL(15,2) NOT NULL,
    status VARCHAR(20) NOT NULL,
    CONSTRAINT pk_cpq_quote PRIMARY KEY (quote_no)
);

-- Quotation lines
CREATE TABLE IF NOT EXISTS cpq.cpq_quote_line (
    quote_no VARCHAR(20) NOT NULL,
    line_no INTEGER NOT NULL,
    material VARCHAR(18) NOT NULL,
    description VARCHAR(120) NOT NULL,
    hsn_code VARCHAR(8) NOT NULL,
    quantity DECIMAL(13,3) NOT NULL,
    uom VARCHAR(3) NOT NULL,
    list_price DECIMAL(15,2) NOT NULL,
    discount_pct DECIMAL(5,2) NOT NULL,
    net_price DECIMAL(15,2) NOT NULL,
    line_amount DECIMAL(15,2) NOT NULL,
    CONSTRAINT pk_cpq_quote_line PRIMARY KEY (quote_no, line_no)
);

-- ---------------------------------------------------------------
-- SYS04 CLM – Contract Lifecycle Management   (schema: clm)
-- ---------------------------------------------------------------

-- Database: clm_db  (CLM – Contract Lifecycle Management)

-- Contract header
CREATE TABLE IF NOT EXISTS clm.clm_contract (
    contract_no VARCHAR(20) NOT NULL,
    contract_type VARCHAR(30) NOT NULL,
    quotation_ref VARCHAR(20),
    customer_legal_name VARCHAR(150) NOT NULL,
    customer_cin CHAR(21) NOT NULL,
    customer_gstin CHAR(15) NOT NULL,
    effective_from DATE NOT NULL,
    valid_to DATE NOT NULL,
    signed_date DATE NOT NULL,
    currency CHAR(3) NOT NULL,
    discount_pct DECIMAL(5,2) NOT NULL,
    payment_terms_code VARCHAR(4) NOT NULL,
    payment_terms_text VARCHAR(150) NOT NULL,
    incoterms_code VARCHAR(3) NOT NULL,
    incoterms_place VARCHAR(80) NOT NULL,
    incoterms_version VARCHAR(4) NOT NULL,
    order_channel VARCHAR(20) NOT NULL,
    governing_law VARCHAR(40),
    status VARCHAR(20) NOT NULL,
    CONSTRAINT pk_clm_contract PRIMARY KEY (contract_no)
);

-- Contracting parties
CREATE TABLE IF NOT EXISTS clm.clm_contract_party (
    contract_no VARCHAR(20) NOT NULL,
    party_role VARCHAR(10) NOT NULL,
    legal_name VARCHAR(150) NOT NULL,
    address VARCHAR(250) NOT NULL,
    cin CHAR(21),
    gstin CHAR(15),
    CONSTRAINT pk_clm_contract_party PRIMARY KEY (contract_no, party_role)
);

-- Authorised signatories
CREATE TABLE IF NOT EXISTS clm.clm_contract_signatory (
    contract_no VARCHAR(20) NOT NULL,
    party_role VARCHAR(10) NOT NULL,
    signatory_name VARCHAR(80) NOT NULL,
    designation VARCHAR(80) NOT NULL,
    signed_place VARCHAR(40),
    signed_date DATE NOT NULL,
    CONSTRAINT pk_clm_contract_signatory PRIMARY KEY (contract_no, party_role)
);

-- Clauses (scope, term, prices, ordering, delivery, payment, rebate, warranty …)
CREATE TABLE IF NOT EXISTS clm.clm_contract_clause (
    contract_no VARCHAR(20) NOT NULL,
    clause_no INTEGER NOT NULL,
    clause_title VARCHAR(60) NOT NULL,
    clause_category VARCHAR(30) NOT NULL,
    clause_text TEXT NOT NULL,
    is_standard BOOLEAN NOT NULL,
    CONSTRAINT pk_clm_contract_clause PRIMARY KEY (contract_no, clause_no)
);

-- Annex A – products, contract prices and customer item codes
CREATE TABLE IF NOT EXISTS clm.clm_price_annex_line (
    contract_no VARCHAR(20) NOT NULL,
    customer_item_code VARCHAR(20) NOT NULL,
    material VARCHAR(18) NOT NULL,
    description VARCHAR(120) NOT NULL,
    hsn_code VARCHAR(8) NOT NULL,
    uom VARCHAR(3) NOT NULL,
    list_price DECIMAL(15,2) NOT NULL,
    discount_pct DECIMAL(5,2) NOT NULL,
    contract_price DECIMAL(15,2) NOT NULL,
    gst_rate_pct DECIMAL(5,2) NOT NULL,
    valid_from DATE NOT NULL,
    valid_to DATE NOT NULL,
    CONSTRAINT pk_clm_price_annex_line PRIMARY KEY (contract_no, customer_item_code)
);

-- Annex B – delivery / billing addresses and contacts
CREATE TABLE IF NOT EXISTS clm.clm_delivery_annex (
    contract_no VARCHAR(20) NOT NULL,
    role VARCHAR(20) NOT NULL,
    address_or_contact VARCHAR(250) NOT NULL,
    gstin CHAR(15),
    CONSTRAINT pk_clm_delivery_annex PRIMARY KEY (contract_no, role)
);

-- Trackable obligations (rebate, warranty, acknowledgement)
CREATE TABLE IF NOT EXISTS clm.clm_obligation (
    obligation_id VARCHAR(20) NOT NULL,
    contract_no VARCHAR(20) NOT NULL,
    obligation_type VARCHAR(30) NOT NULL,
    description VARCHAR(250) NOT NULL,
    threshold_amount DECIMAL(15,2),
    rate_pct DECIMAL(5,2),
    duration_months INTEGER,
    CONSTRAINT pk_clm_obligation PRIMARY KEY (obligation_id)
);

-- ---------------------------------------------------------------
-- SYS05 MDG – Master Data Governance (customer change requests)   (schema: mdg)
-- ---------------------------------------------------------------

-- Database: mdg_db  (MDG – Master Data Governance (customer change requests))

-- Customer creation change request with maker-checker
CREATE TABLE IF NOT EXISTS mdg.mdg_change_request (
    cr_no VARCHAR(20) NOT NULL,
    cr_type VARCHAR(30) NOT NULL,
    source_request_no VARCHAR(20) NOT NULL,
    maker_user VARCHAR(40) NOT NULL,
    created_at TIMESTAMP NOT NULL,
    checker_user VARCHAR(40),
    approved_at TIMESTAMP,
    status VARCHAR(20) NOT NULL,
    erp_bp_number VARCHAR(10),
    CONSTRAINT pk_mdg_change_request PRIMARY KEY (cr_no)
);

-- Staged legal-entity data extracted from the documents
CREATE TABLE IF NOT EXISTS mdg.mdg_cr_bp_general (
    cr_no VARCHAR(20) NOT NULL,
    legal_name VARCHAR(150) NOT NULL,
    trade_name VARCHAR(100),
    constitution VARCHAR(60) NOT NULL,
    incorporation_date DATE NOT NULL,
    cin CHAR(21) NOT NULL,
    roc VARCHAR(30),
    pan CHAR(10) NOT NULL,
    tan CHAR(10),
    industry VARCHAR(120),
    website VARCHAR(120),
    msme_status VARCHAR(60),
    listed_company BOOLEAN,
    order_channel VARCHAR(20),
    invoice_delivery_email VARCHAR(120),
    our_vendor_code_at_customer VARCHAR(20),
    requested_payment_terms VARCHAR(4),
    requested_incoterms VARCHAR(80),
    cif_signed_by VARCHAR(80),
    cif_signed_date DATE,
    CONSTRAINT pk_mdg_cr_bp_general PRIMARY KEY (cr_no)
);

-- Staged addresses per partner role
CREATE TABLE IF NOT EXISTS mdg.mdg_cr_address (
    cr_no VARCHAR(20) NOT NULL,
    partner_role VARCHAR(10) NOT NULL,
    street VARCHAR(120) NOT NULL,
    locality VARCHAR(80),
    city VARCHAR(60) NOT NULL,
    postal_code CHAR(6) NOT NULL,
    state_code CHAR(2) NOT NULL,
    country CHAR(2) NOT NULL,
    gstin CHAR(15),
    contact VARCHAR(120),
    CONSTRAINT pk_mdg_cr_address PRIMARY KEY (cr_no, partner_role)
);

-- Staged tax numbers
CREATE TABLE IF NOT EXISTS mdg.mdg_cr_tax_number (
    cr_no VARCHAR(20) NOT NULL,
    tax_type VARCHAR(6) NOT NULL,
    tax_number VARCHAR(15) NOT NULL,
    state_code CHAR(2),
    registration_type VARCHAR(30),
    gst_liability_date DATE,
    CONSTRAINT pk_mdg_cr_tax_number PRIMARY KEY (cr_no, tax_type, tax_number)
);

-- Staged bank account
CREATE TABLE IF NOT EXISTS mdg.mdg_cr_bank (
    cr_no VARCHAR(20) NOT NULL,
    account_number VARCHAR(20) NOT NULL,
    account_holder VARCHAR(150) NOT NULL,
    bank_name VARCHAR(80) NOT NULL,
    branch VARCHAR(120) NOT NULL,
    ifsc CHAR(11) NOT NULL,
    micr CHAR(9),
    account_type VARCHAR(20) NOT NULL,
    currency CHAR(3) NOT NULL,
    letter_date DATE NOT NULL,
    bank_signatory VARCHAR(80),
    CONSTRAINT pk_mdg_cr_bank PRIMARY KEY (cr_no, account_number)
);

-- Staged contacts
CREATE TABLE IF NOT EXISTS mdg.mdg_cr_contact (
    cr_no VARCHAR(20) NOT NULL,
    contact_function VARCHAR(30) NOT NULL,
    full_name VARCHAR(80) NOT NULL,
    designation VARCHAR(80),
    email VARCHAR(120) NOT NULL,
    phone VARCHAR(25),
    CONSTRAINT pk_mdg_cr_contact PRIMARY KEY (cr_no, contact_function)
);

-- Shareholders ≥10% / beneficial owners (KYC)
CREATE TABLE IF NOT EXISTS mdg.mdg_cr_owner (
    cr_no VARCHAR(20) NOT NULL,
    owner_name VARCHAR(150) NOT NULL,
    relationship VARCHAR(60) NOT NULL,
    holding_pct DECIMAL(5,2) NOT NULL,
    CONSTRAINT pk_mdg_cr_owner PRIMARY KEY (cr_no, owner_name)
);

-- Results of document and third-party validations
CREATE TABLE IF NOT EXISTS mdg.mdg_validation_result (
    validation_id VARCHAR(20) NOT NULL,
    cr_no VARCHAR(20) NOT NULL,
    check_type VARCHAR(40) NOT NULL,
    checked_value VARCHAR(60) NOT NULL,
    evidence_source VARCHAR(60) NOT NULL,
    result VARCHAR(20) NOT NULL,
    match_score INTEGER,
    checked_at TIMESTAMP NOT NULL,
    CONSTRAINT pk_mdg_validation_result PRIMARY KEY (validation_id)
);

-- Field-level change audit
CREATE TABLE IF NOT EXISTS mdg.mdg_audit_log (
    audit_id VARCHAR(20) NOT NULL,
    cr_no VARCHAR(20) NOT NULL,
    object_name VARCHAR(40) NOT NULL,
    field_name VARCHAR(40) NOT NULL,
    old_value VARCHAR(250),
    new_value VARCHAR(250),
    changed_by VARCHAR(40) NOT NULL,
    changed_at TIMESTAMP NOT NULL,
    CONSTRAINT pk_mdg_audit_log PRIMARY KEY (audit_id)
);

-- ---------------------------------------------------------------
-- SYS06 Compliance – Sanctions Screening & Third-Party Verification   (schema: compliance)
-- ---------------------------------------------------------------

-- Database: cmp_db  (Compliance – Sanctions Screening & Third-Party Verification)

-- Loaded sanctions / export-control list entries
CREATE TABLE IF NOT EXISTS compliance.cmp_watchlist_entry (
    list_entry_id VARCHAR(10) NOT NULL,
    entry_name VARCHAR(150) NOT NULL,
    alias VARCHAR(150),
    country CHAR(2),
    party_type VARCHAR(20) NOT NULL,
    list_name VARCHAR(60) NOT NULL,
    date_listed DATE,
    list_version_date DATE NOT NULL,
    CONSTRAINT pk_cmp_watchlist_entry PRIMARY KEY (list_entry_id)
);

-- Screening run per change request
CREATE TABLE IF NOT EXISTS compliance.cmp_screening_request (
    screening_id VARCHAR(20) NOT NULL,
    mdg_cr_no VARCHAR(20) NOT NULL,
    list_version_date DATE NOT NULL,
    screened_at TIMESTAMP NOT NULL,
    overall_result VARCHAR(20) NOT NULL,
    CONSTRAINT pk_cmp_screening_request PRIMARY KEY (screening_id)
);

-- Each party screened and its result
CREATE TABLE IF NOT EXISTS compliance.cmp_screened_party (
    screening_id VARCHAR(20) NOT NULL,
    party_seq INTEGER NOT NULL,
    party_name VARCHAR(150) NOT NULL,
    party_type VARCHAR(20) NOT NULL,
    country CHAR(2) NOT NULL,
    result VARCHAR(20) NOT NULL,
    best_match_entry_id VARCHAR(10),
    action VARCHAR(30) NOT NULL,
    CONSTRAINT pk_cmp_screened_party PRIMARY KEY (screening_id, party_seq)
);

-- Registry, GST and bank verification responses
CREATE TABLE IF NOT EXISTS compliance.cmp_registry_verification (
    verification_id VARCHAR(20) NOT NULL,
    mdg_cr_no VARCHAR(20) NOT NULL,
    register_type VARCHAR(30) NOT NULL,
    lookup_key VARCHAR(30) NOT NULL,
    response_status VARCHAR(20) NOT NULL,
    response_name VARCHAR(150),
    name_match_score INTEGER,
    response_json TEXT,
    verified_at TIMESTAMP NOT NULL,
    CONSTRAINT pk_cmp_registry_verification PRIMARY KEY (verification_id)
);

-- ---------------------------------------------------------------
-- SYS07 ERP – Customer Master (Business Partner)   (schema: erp)
-- ---------------------------------------------------------------

-- Database: erp_cm_db  (ERP – Customer Master (Business Partner))

-- Business partner – general data
CREATE TABLE IF NOT EXISTS erp.erp_business_partner (
    bp_number VARCHAR(10) NOT NULL,
    bp_category VARCHAR(12) NOT NULL,
    bp_grouping VARCHAR(10) NOT NULL,
    legal_name VARCHAR(150) NOT NULL,
    search_term VARCHAR(20) NOT NULL,
    trade_name VARCHAR(100),
    constitution VARCHAR(60),
    incorporation_date DATE,
    cin CHAR(21) UNIQUE,
    industry VARCHAR(120),
    language CHAR(2) NOT NULL,
    mdg_cr_no VARCHAR(20),
    crm_account_id VARCHAR(20),
    created_by VARCHAR(40) NOT NULL,
    created_on DATE NOT NULL,
    CONSTRAINT pk_erp_business_partner PRIMARY KEY (bp_number)
);

-- Addresses (registered office, plants)
CREATE TABLE IF NOT EXISTS erp.erp_bp_address (
    address_id VARCHAR(12) NOT NULL,
    bp_number VARCHAR(10) NOT NULL,
    address_usage VARCHAR(20) NOT NULL,
    street VARCHAR(120) NOT NULL,
    locality VARCHAR(80),
    city VARCHAR(60) NOT NULL,
    postal_code CHAR(6) NOT NULL,
    region_code CHAR(2) NOT NULL,
    country CHAR(2) NOT NULL,
    phone VARCHAR(25),
    email VARCHAR(120),
    CONSTRAINT pk_erp_bp_address PRIMARY KEY (address_id)
);

-- Tax numbers (PAN, GSTIN per state, TAN)
CREATE TABLE IF NOT EXISTS erp.erp_bp_tax_number (
    bp_number VARCHAR(10) NOT NULL,
    tax_type VARCHAR(6) NOT NULL,
    tax_number VARCHAR(15) NOT NULL,
    region_code CHAR(2),
    valid_from DATE,
    verified_flag BOOLEAN NOT NULL,
    CONSTRAINT pk_erp_bp_tax_number PRIMARY KEY (bp_number, tax_type, tax_number)
);

-- Bank details for payments and refunds
CREATE TABLE IF NOT EXISTS erp.erp_bp_bank (
    bp_number VARCHAR(10) NOT NULL,
    bank_seq CHAR(4) NOT NULL,
    bank_country CHAR(2) NOT NULL,
    bank_key_ifsc CHAR(11) NOT NULL,
    account_number VARCHAR(20) NOT NULL,
    account_holder VARCHAR(150) NOT NULL,
    bank_name VARCHAR(80) NOT NULL,
    branch VARCHAR(120),
    micr CHAR(9),
    account_type VARCHAR(20),
    validated_flag BOOLEAN NOT NULL,
    CONSTRAINT pk_erp_bp_bank PRIMARY KEY (bp_number, bank_seq)
);

-- Contact persons
CREATE TABLE IF NOT EXISTS erp.erp_bp_contact (
    contact_person_id VARCHAR(10) NOT NULL,
    bp_number VARCHAR(10) NOT NULL,
    contact_function VARCHAR(30) NOT NULL,
    full_name VARCHAR(80) NOT NULL,
    designation VARCHAR(80),
    email VARCHAR(120) NOT NULL,
    phone VARCHAR(25),
    CONSTRAINT pk_erp_bp_contact PRIMARY KEY (contact_person_id)
);

-- Customer financial data per company code
CREATE TABLE IF NOT EXISTS erp.erp_customer_company_code (
    bp_number VARCHAR(10) NOT NULL,
    company_code CHAR(4) NOT NULL,
    reconciliation_account VARCHAR(10) NOT NULL,
    payment_terms VARCHAR(4) NOT NULL,
    payment_method VARCHAR(20),
    einvoice_email VARCHAR(120),
    tan CHAR(10),
    CONSTRAINT pk_erp_customer_company_code PRIMARY KEY (bp_number, company_code)
);

-- Customer sales-area data
CREATE TABLE IF NOT EXISTS erp.erp_customer_sales_area (
    bp_number VARCHAR(10) NOT NULL,
    sales_org CHAR(4) NOT NULL,
    distribution_channel CHAR(2) NOT NULL,
    division CHAR(2) NOT NULL,
    currency CHAR(3) NOT NULL,
    payment_terms VARCHAR(4) NOT NULL,
    incoterms_code VARCHAR(3) NOT NULL,
    incoterms_place VARCHAR(80) NOT NULL,
    delivering_plant CHAR(4) NOT NULL,
    shipping_point CHAR(4),
    tax_classification CHAR(1) NOT NULL,
    order_channel VARCHAR(20) NOT NULL,
    our_vendor_code_at_customer VARCHAR(20),
    sales_rep VARCHAR(80),
    CONSTRAINT pk_erp_customer_sales_area PRIMARY KEY (bp_number, sales_org, distribution_channel, division)
);

-- Partner functions SP / SH / BP / PY
CREATE TABLE IF NOT EXISTS erp.erp_partner_function (
    bp_number VARCHAR(10) NOT NULL,
    sales_org CHAR(4) NOT NULL,
    distribution_channel CHAR(2) NOT NULL,
    division CHAR(2) NOT NULL,
    partner_function CHAR(2) NOT NULL,
    counter INTEGER NOT NULL,
    partner_bp_number VARCHAR(10) NOT NULL,
    address_id VARCHAR(12),
    gstin CHAR(15),
    default_flag BOOLEAN NOT NULL,
    CONSTRAINT pk_erp_partner_function PRIMARY KEY (bp_number, sales_org, distribution_channel, division, partner_function, counter)
);

-- Customer item code → Aurevo material (from Annex A)
CREATE TABLE IF NOT EXISTS erp.erp_customer_material_info (
    sales_org CHAR(4) NOT NULL,
    distribution_channel CHAR(2) NOT NULL,
    bp_number VARCHAR(10) NOT NULL,
    material VARCHAR(18) NOT NULL,
    customer_material_no VARCHAR(20) NOT NULL,
    customer_uom VARCHAR(3) NOT NULL,
    source_contract_no VARCHAR(20),
    CONSTRAINT pk_erp_customer_material_info PRIMARY KEY (sales_org, distribution_channel, bp_number, material)
);

-- ---------------------------------------------------------------
-- SYS08 ERP – Product / Material Master   (schema: erp)
-- ---------------------------------------------------------------

-- Database: erp_mm_db  (ERP – Product / Material Master)

-- Units of measure
CREATE TABLE IF NOT EXISTS erp.erp_uom (
    uom VARCHAR(3) NOT NULL,
    description VARCHAR(40) NOT NULL,
    CONSTRAINT pk_erp_uom PRIMARY KEY (uom)
);

-- HSN code and GST rate
CREATE TABLE IF NOT EXISTS erp.erp_hsn_gst_rate (
    hsn_code VARCHAR(8) NOT NULL,
    description VARCHAR(80) NOT NULL,
    gst_rate_pct DECIMAL(5,2) NOT NULL,
    valid_from DATE NOT NULL,
    CONSTRAINT pk_erp_hsn_gst_rate PRIMARY KEY (hsn_code)
);

-- Material general data
CREATE TABLE IF NOT EXISTS erp.erp_material (
    material VARCHAR(18) NOT NULL,
    description VARCHAR(120) NOT NULL,
    material_type VARCHAR(4) NOT NULL,
    base_uom VARCHAR(3) NOT NULL,
    hsn_code VARCHAR(8) NOT NULL,
    material_group VARCHAR(20),
    CONSTRAINT pk_erp_material PRIMARY KEY (material)
);

-- Sales view
CREATE TABLE IF NOT EXISTS erp.erp_material_sales (
    material VARCHAR(18) NOT NULL,
    sales_org CHAR(4) NOT NULL,
    distribution_channel CHAR(2) NOT NULL,
    sales_uom VARCHAR(3) NOT NULL,
    delivering_plant CHAR(4) NOT NULL,
    tax_classification CHAR(1) NOT NULL,
    item_category_group VARCHAR(4) NOT NULL,
    CONSTRAINT pk_erp_material_sales PRIMARY KEY (material, sales_org, distribution_channel)
);

-- Plant view (availability check)
CREATE TABLE IF NOT EXISTS erp.erp_material_plant (
    material VARCHAR(18) NOT NULL,
    plant CHAR(4) NOT NULL,
    availability_check_group VARCHAR(4) NOT NULL,
    shipping_point CHAR(4) NOT NULL,
    picking_packing_days INTEGER NOT NULL,
    CONSTRAINT pk_erp_material_plant PRIMARY KEY (material, plant)
);

-- ---------------------------------------------------------------
-- SYS09 ERP – Pricing, Contracts & Payment Terms   (schema: erp)
-- ---------------------------------------------------------------

-- Database: erp_pr_db  (ERP – Pricing, Contracts & Payment Terms)

-- Payment terms
CREATE TABLE IF NOT EXISTS erp.erp_payment_terms (
    payment_terms_code VARCHAR(4) NOT NULL,
    description VARCHAR(80) NOT NULL,
    net_days INTEGER NOT NULL,
    standard_flag BOOLEAN NOT NULL,
    CONSTRAINT pk_erp_payment_terms PRIMARY KEY (payment_terms_code)
);

-- Incoterms
CREATE TABLE IF NOT EXISTS erp.erp_incoterms (
    incoterms_code VARCHAR(3) NOT NULL,
    version VARCHAR(4) NOT NULL,
    description VARCHAR(60) NOT NULL,
    CONSTRAINT pk_erp_incoterms PRIMARY KEY (incoterms_code)
);

-- Pricing and tax condition types
CREATE TABLE IF NOT EXISTS erp.erp_condition_type (
    condition_type VARCHAR(4) NOT NULL,
    description VARCHAR(60) NOT NULL,
    calculation_type VARCHAR(12) NOT NULL,
    condition_class VARCHAR(12) NOT NULL,
    CONSTRAINT pk_erp_condition_type PRIMARY KEY (condition_type)
);

-- Condition records (list price and contract price per customer/material)
CREATE TABLE IF NOT EXISTS erp.erp_condition_record (
    condition_record_no VARCHAR(12) NOT NULL,
    condition_type VARCHAR(4) NOT NULL,
    key_combination VARCHAR(30) NOT NULL,
    sales_org CHAR(4) NOT NULL,
    distribution_channel CHAR(2) NOT NULL,
    bp_number VARCHAR(10),
    material VARCHAR(18) NOT NULL,
    amount DECIMAL(15,2) NOT NULL,
    currency CHAR(3) NOT NULL,
    per_quantity INTEGER NOT NULL,
    uom VARCHAR(3) NOT NULL,
    valid_from DATE NOT NULL,
    valid_to DATE NOT NULL,
    source_reference VARCHAR(40) NOT NULL,
    CONSTRAINT pk_erp_condition_record PRIMARY KEY (condition_record_no)
);

-- ERP outline agreement mirroring the signed supply agreement
CREATE TABLE IF NOT EXISTS erp.erp_sales_contract (
    contract_doc_no VARCHAR(10) NOT NULL,
    external_contract_no VARCHAR(20) UNIQUE,
    bp_number VARCHAR(10) NOT NULL,
    sales_org CHAR(4) NOT NULL,
    distribution_channel CHAR(2) NOT NULL,
    division CHAR(2) NOT NULL,
    valid_from DATE NOT NULL,
    valid_to DATE NOT NULL,
    payment_terms VARCHAR(4) NOT NULL,
    incoterms_code VARCHAR(3) NOT NULL,
    incoterms_place VARCHAR(80) NOT NULL,
    currency CHAR(3) NOT NULL,
    status VARCHAR(12) NOT NULL,
    CONSTRAINT pk_erp_sales_contract PRIMARY KEY (contract_doc_no)
);

-- Volume rebate agreements (only where the contract grants one)
CREATE TABLE IF NOT EXISTS erp.erp_rebate_agreement (
    rebate_agreement_no VARCHAR(10) NOT NULL,
    external_contract_no VARCHAR(20) NOT NULL,
    bp_number VARCHAR(10) NOT NULL,
    rate_pct DECIMAL(5,2) NOT NULL,
    threshold_amount DECIMAL(15,2) NOT NULL,
    settlement_rule VARCHAR(120) NOT NULL,
    valid_from DATE NOT NULL,
    valid_to DATE NOT NULL,
    CONSTRAINT pk_erp_rebate_agreement PRIMARY KEY (rebate_agreement_no)
);

-- GST determination by place of supply
CREATE TABLE IF NOT EXISTS erp.erp_tax_determination (
    rule_id VARCHAR(10) NOT NULL,
    supply_type VARCHAR(12) NOT NULL,
    condition_type VARCHAR(4) NOT NULL,
    rate_pct DECIMAL(5,2) NOT NULL,
    seller_state_code CHAR(2) NOT NULL,
    CONSTRAINT pk_erp_tax_determination PRIMARY KEY (rule_id)
);

-- ---------------------------------------------------------------
-- SYS10 ERP – Credit Management   (schema: erp)
-- ---------------------------------------------------------------

-- Database: erp_cr_db  (ERP – Credit Management)

-- Credit profile per customer and segment
CREATE TABLE IF NOT EXISTS erp.cr_credit_profile (
    bp_number VARCHAR(10) NOT NULL,
    credit_segment CHAR(4) NOT NULL,
    pan CHAR(10) NOT NULL,
    risk_class VARCHAR(20) NOT NULL,
    credit_limit DECIMAL(15,2) NOT NULL,
    currency CHAR(3) NOT NULL,
    approved_payment_terms VARCHAR(4) NOT NULL,
    security_required VARCHAR(40),
    next_review_date DATE NOT NULL,
    approval_ref VARCHAR(20) NOT NULL,
    auto_release_rule VARCHAR(120) NOT NULL,
    CONSTRAINT pk_cr_credit_profile PRIMARY KEY (bp_number, credit_segment)
);

-- Credit limit approval decision and basis
CREATE TABLE IF NOT EXISTS erp.cr_credit_approval (
    approval_ref VARCHAR(20) NOT NULL,
    approval_date DATE NOT NULL,
    setup_request_no VARCHAR(20),
    customer_name VARCHAR(150) NOT NULL,
    requested_limit DECIMAL(15,2) NOT NULL,
    approved_limit DECIMAL(15,2) NOT NULL,
    bureau_score INTEGER,
    years_in_business INTEGER,
    payment_behaviour VARCHAR(80),
    audited_turnover DECIMAL(17,2),
    litigation VARCHAR(60),
    approved_by VARCHAR(80) NOT NULL,
    CONSTRAINT pk_cr_credit_approval PRIMARY KEY (approval_ref)
);

-- Credit exposure as of a date
CREATE TABLE IF NOT EXISTS erp.cr_exposure_snapshot (
    as_of_date DATE NOT NULL,
    bp_number VARCHAR(10) NOT NULL,
    open_orders DECIMAL(15,2) NOT NULL,
    open_deliveries DECIMAL(15,2) NOT NULL,
    receivables DECIMAL(15,2) NOT NULL,
    overdue_items VARCHAR(20) NOT NULL,
    total_exposure DECIMAL(15,2) NOT NULL,
    available_credit DECIMAL(15,2) NOT NULL,
    CONSTRAINT pk_cr_exposure_snapshot PRIMARY KEY (as_of_date, bp_number)
);

-- Automatic credit check per sales order
CREATE TABLE IF NOT EXISTS erp.cr_credit_check_log (
    check_id VARCHAR(20) NOT NULL,
    so_number VARCHAR(10) NOT NULL,
    bp_number VARCHAR(10) NOT NULL,
    check_ts TIMESTAMP NOT NULL,
    order_value DECIMAL(15,2) NOT NULL,
    available_credit_before DECIMAL(15,2) NOT NULL,
    overdue_flag BOOLEAN NOT NULL,
    result VARCHAR(20) NOT NULL,
    release_status VARCHAR(20) NOT NULL,
    CONSTRAINT pk_cr_credit_check_log PRIMARY KEY (check_id)
);

-- ---------------------------------------------------------------
-- SYS11 IDP – Intelligent Document Processing (document capture & extraction)   (schema: idp)
-- ---------------------------------------------------------------

-- Database: idp_db  (IDP – Intelligent Document Processing (document capture & extraction))

-- Captured document
CREATE TABLE IF NOT EXISTS idp.idp_document (
    capture_id VARCHAR(20) NOT NULL,
    source_channel VARCHAR(20) NOT NULL,
    source_message_id VARCHAR(200),
    file_name VARCHAR(200) NOT NULL,
    document_class VARCHAR(40) NOT NULL,
    page_count INTEGER NOT NULL,
    captured_at TIMESTAMP NOT NULL,
    overall_confidence DECIMAL(5,2),
    status VARCHAR(20) NOT NULL,
    dms_document_id VARCHAR(20),
    CONSTRAINT pk_idp_document PRIMARY KEY (capture_id)
);

-- Key-value fields extracted from any document class
CREATE TABLE IF NOT EXISTS idp.idp_extracted_field (
    capture_id VARCHAR(20) NOT NULL,
    field_name VARCHAR(60) NOT NULL,
    occurrence INTEGER NOT NULL,
    raw_value VARCHAR(500),
    normalised_value VARCHAR(500),
    page_no INTEGER,
    confidence DECIMAL(5,2),
    validated_by VARCHAR(40),
    CONSTRAINT pk_idp_extracted_field PRIMARY KEY (capture_id, field_name, occurrence)
);

-- Extracted purchase order header
CREATE TABLE IF NOT EXISTS idp.idp_po_header (
    capture_id VARCHAR(20) NOT NULL,
    customer_po_no VARCHAR(35) NOT NULL,
    po_date DATE NOT NULL,
    buyer_name VARCHAR(150) NOT NULL,
    buyer_gstin CHAR(15),
    buyer_cin CHAR(21),
    vendor_code VARCHAR(20),
    contract_ref VARCHAR(20),
    currency CHAR(3) NOT NULL,
    payment_terms_text VARCHAR(80),
    delivery_terms_text VARCHAR(80),
    requested_delivery_date DATE NOT NULL,
    bill_to_text VARCHAR(250),
    bill_to_gstin CHAR(15),
    ship_to_text VARCHAR(250) NOT NULL,
    ship_to_gstin CHAR(15),
    subtotal DECIMAL(15,2) NOT NULL,
    tax_label VARCHAR(30),
    tax_amount DECIMAL(15,2) NOT NULL,
    total_amount DECIMAL(15,2) NOT NULL,
    prepared_by VARCHAR(80),
    approved_by VARCHAR(80),
    CONSTRAINT pk_idp_po_header PRIMARY KEY (capture_id)
);

-- Extracted purchase order lines
CREATE TABLE IF NOT EXISTS idp.idp_po_line (
    capture_id VARCHAR(20) NOT NULL,
    line_no INTEGER NOT NULL,
    customer_item_code VARCHAR(20) NOT NULL,
    vendor_part_no VARCHAR(18),
    description VARCHAR(120),
    hsn_code VARCHAR(8),
    quantity DECIMAL(13,3) NOT NULL,
    uom VARCHAR(3) NOT NULL,
    unit_price DECIMAL(15,2) NOT NULL,
    line_amount DECIMAL(15,2) NOT NULL,
    CONSTRAINT pk_idp_po_line PRIMARY KEY (capture_id, line_no)
);

-- ---------------------------------------------------------------
-- SYS12 Integration Platform – EDI/B2B Gateway & Middleware   (schema: integration)
-- ---------------------------------------------------------------

-- Database: int_db  (Integration Platform – EDI/B2B Gateway & Middleware)

-- EDI trading partner profile (C02 Kaveri example)
CREATE TABLE IF NOT EXISTS integration.int_trading_partner (
    partner_id VARCHAR(20) NOT NULL,
    partner_name VARCHAR(150) NOT NULL,
    isa_qualifier CHAR(2) NOT NULL,
    isa_id VARCHAR(15) UNIQUE,
    gs_id VARCHAR(15) NOT NULL,
    our_isa_id VARCHAR(15) NOT NULL,
    x12_version VARCHAR(6) NOT NULL,
    transactions VARCHAR(40) NOT NULL,
    erp_bp_number VARCHAR(10),
    CONSTRAINT pk_int_trading_partner PRIMARY KEY (partner_id)
);

-- EDI N1 location codes → ERP partners
CREATE TABLE IF NOT EXISTS integration.int_partner_location_xref (
    partner_id VARCHAR(20) NOT NULL,
    n1_qualifier CHAR(2) NOT NULL,
    location_code VARCHAR(20) NOT NULL,
    erp_partner_function CHAR(2) NOT NULL,
    erp_bp_number VARCHAR(10) NOT NULL,
    CONSTRAINT pk_int_partner_location_xref PRIMARY KEY (partner_id, n1_qualifier, location_code)
);

-- EDI interchanges in and out
CREATE TABLE IF NOT EXISTS integration.int_edi_interchange (
    interchange_id VARCHAR(20) NOT NULL,
    partner_id VARCHAR(20) NOT NULL,
    direction VARCHAR(8) NOT NULL,
    isa_control_no CHAR(9) NOT NULL,
    gs_control_no VARCHAR(9) NOT NULL,
    interchange_ts TIMESTAMP NOT NULL,
    test_indicator CHAR(1) NOT NULL,
    raw_file VARCHAR(200) NOT NULL,
    status VARCHAR(20) NOT NULL,
    CONSTRAINT pk_int_edi_interchange PRIMARY KEY (interchange_id)
);

-- Translated 850 purchase order header
CREATE TABLE IF NOT EXISTS integration.int_edi_850_header (
    transaction_id VARCHAR(20) NOT NULL,
    interchange_id VARCHAR(20) NOT NULL,
    st_control_no VARCHAR(9) NOT NULL,
    purpose_code CHAR(2) NOT NULL,
    po_type CHAR(2) NOT NULL,
    po_number VARCHAR(22) NOT NULL,
    po_date DATE NOT NULL,
    currency CHAR(3) NOT NULL,
    contract_ref VARCHAR(30),
    vendor_ref VARCHAR(30),
    terms_net_days INTEGER,
    requested_delivery_date DATE NOT NULL,
    buyer_code VARCHAR(20),
    ship_to_code VARCHAR(20) NOT NULL,
    bill_to_code VARCHAR(20),
    CONSTRAINT pk_int_edi_850_header PRIMARY KEY (transaction_id)
);

-- Translated 850 PO1 lines
CREATE TABLE IF NOT EXISTS integration.int_edi_850_line (
    transaction_id VARCHAR(20) NOT NULL,
    line_no INTEGER NOT NULL,
    quantity DECIMAL(13,3) NOT NULL,
    uom VARCHAR(3) NOT NULL,
    unit_price DECIMAL(15,2) NOT NULL,
    buyer_part_no VARCHAR(20),
    vendor_part_no VARCHAR(18),
    CONSTRAINT pk_int_edi_850_line PRIMARY KEY (transaction_id, line_no)
);

-- System-to-system message monitoring
CREATE TABLE IF NOT EXISTS integration.int_message_log (
    message_id VARCHAR(30) NOT NULL,
    interface_name VARCHAR(60) NOT NULL,
    source_system VARCHAR(20) NOT NULL,
    target_system VARCHAR(20) NOT NULL,
    business_key VARCHAR(40) NOT NULL,
    sent_at TIMESTAMP NOT NULL,
    status VARCHAR(12) NOT NULL,
    CONSTRAINT pk_int_message_log PRIMARY KEY (message_id)
);

-- Cross-system identifier map
CREATE TABLE IF NOT EXISTS integration.int_key_mapping (
    object_type VARCHAR(20) NOT NULL,
    canonical_key VARCHAR(40) NOT NULL,
    system_code VARCHAR(20) NOT NULL,
    system_key VARCHAR(60) NOT NULL,
    valid_from DATE NOT NULL,
    CONSTRAINT pk_int_key_mapping PRIMARY KEY (object_type, canonical_key, system_code)
);

-- ---------------------------------------------------------------
-- SYS13 OMS – Order Management / Order Desk Orchestration   (schema: oms)
-- ---------------------------------------------------------------

-- Database: oms_db  (OMS – Order Management / Order Desk Orchestration)

-- Order desk policies
CREATE TABLE IF NOT EXISTS oms.oms_policy_rule (
    rule_code VARCHAR(20) NOT NULL,
    policy_name VARCHAR(40) NOT NULL,
    rule_text VARCHAR(300) NOT NULL,
    parameter_value VARCHAR(40),
    CONSTRAINT pk_oms_policy_rule PRIMARY KEY (rule_code)
);

-- One record per received customer PO
CREATE TABLE IF NOT EXISTS oms.oms_order_intake (
    intake_id VARCHAR(20) NOT NULL,
    channel VARCHAR(12) NOT NULL,
    source_reference VARCHAR(200) NOT NULL,
    idp_capture_id VARCHAR(20),
    edi_transaction_id VARCHAR(20),
    case_id VARCHAR(20),
    sold_to_bp VARCHAR(10),
    customer_po_no VARCHAR(35),
    po_date DATE NOT NULL,
    received_at TIMESTAMP NOT NULL,
    contract_ref VARCHAR(20),
    ship_to_bp VARCHAR(10) NOT NULL,
    requested_delivery_date DATE NOT NULL,
    po_total_incl_tax DECIMAL(15,2) NOT NULL,
    ack_due_at TIMESTAMP NOT NULL,
    erp_so_number VARCHAR(10),
    status VARCHAR(30) NOT NULL,
    CONSTRAINT pk_oms_order_intake PRIMARY KEY (intake_id),
    CONSTRAINT uq_oms_order_intake_1 UNIQUE (sold_to_bp, customer_po_no)
);

-- PO lines with mapping and price comparison
CREATE TABLE IF NOT EXISTS oms.oms_order_intake_line (
    intake_id VARCHAR(20) NOT NULL,
    line_no INTEGER NOT NULL,
    customer_item_code VARCHAR(20) NOT NULL,
    mapped_material VARCHAR(18) NOT NULL,
    quantity DECIMAL(13,3) NOT NULL,
    uom VARCHAR(3) NOT NULL,
    po_unit_price DECIMAL(15,2) NOT NULL,
    contract_price DECIMAL(15,2) NOT NULL,
    price_variance_pct DECIMAL(7,3) NOT NULL,
    CONSTRAINT pk_oms_order_intake_line PRIMARY KEY (intake_id, line_no)
);

-- Validation results per intake
CREATE TABLE IF NOT EXISTS oms.oms_validation_check (
    check_id VARCHAR(20) NOT NULL,
    intake_id VARCHAR(20) NOT NULL,
    rule_code VARCHAR(20) NOT NULL,
    result VARCHAR(12) NOT NULL,
    detail VARCHAR(250),
    checked_at TIMESTAMP NOT NULL,
    CONSTRAINT pk_oms_validation_check PRIMARY KEY (check_id)
);

-- Order status timeline
CREATE TABLE IF NOT EXISTS oms.oms_order_status_event (
    event_id VARCHAR(20) NOT NULL,
    intake_id VARCHAR(20) NOT NULL,
    status VARCHAR(30) NOT NULL,
    event_ts TIMESTAMP NOT NULL,
    actor VARCHAR(40) NOT NULL,
    CONSTRAINT pk_oms_order_status_event PRIMARY KEY (event_id)
);

-- Order acknowledgement sent to the customer
CREATE TABLE IF NOT EXISTS oms.oms_acknowledgement (
    ack_id VARCHAR(20) NOT NULL,
    intake_id VARCHAR(20) NOT NULL,
    ack_channel VARCHAR(20) NOT NULL,
    recipient VARCHAR(120) NOT NULL,
    confirmed_delivery_date DATE NOT NULL,
    sent_at TIMESTAMP NOT NULL,
    sla_met BOOLEAN NOT NULL,
    CONSTRAINT pk_oms_acknowledgement PRIMARY KEY (ack_id)
);

-- ---------------------------------------------------------------
-- SYS14 ERP – Sales & Distribution (Sales Orders)   (schema: erp)
-- ---------------------------------------------------------------

-- Database: erp_sd_db  (ERP – Sales & Distribution (Sales Orders))

-- Sales order header
CREATE TABLE IF NOT EXISTS erp.sd_sales_order (
    so_number VARCHAR(10) NOT NULL,
    order_type VARCHAR(4) NOT NULL,
    sales_org CHAR(4) NOT NULL,
    distribution_channel CHAR(2) NOT NULL,
    division CHAR(2) NOT NULL,
    sold_to_bp VARCHAR(10),
    customer_po_no VARCHAR(35),
    customer_po_date DATE NOT NULL,
    po_channel VARCHAR(12) NOT NULL,
    contract_doc_no VARCHAR(10),
    requested_delivery_date DATE NOT NULL,
    payment_terms VARCHAR(4) NOT NULL,
    incoterms_code VARCHAR(3) NOT NULL,
    incoterms_place VARCHAR(80) NOT NULL,
    currency CHAR(3) NOT NULL,
    net_value DECIMAL(15,2) NOT NULL,
    tax_value DECIMAL(15,2) NOT NULL,
    gross_value DECIMAL(15,2) NOT NULL,
    credit_status VARCHAR(12) NOT NULL,
    overall_status VARCHAR(30) NOT NULL,
    created_by VARCHAR(40) NOT NULL,
    created_at TIMESTAMP NOT NULL,
    CONSTRAINT pk_sd_sales_order PRIMARY KEY (so_number),
    CONSTRAINT uq_sd_sales_order_1 UNIQUE (sold_to_bp, customer_po_no)
);

-- Partners on the order
CREATE TABLE IF NOT EXISTS erp.sd_order_partner (
    so_number VARCHAR(10) NOT NULL,
    partner_function CHAR(2) NOT NULL,
    bp_number VARCHAR(10) NOT NULL,
    address_text VARCHAR(250) NOT NULL,
    gstin CHAR(15),
    state_code CHAR(2) NOT NULL,
    CONSTRAINT pk_sd_order_partner PRIMARY KEY (so_number, partner_function)
);

-- Order items
CREATE TABLE IF NOT EXISTS erp.sd_order_item (
    so_number VARCHAR(10) NOT NULL,
    item_no INTEGER NOT NULL,
    material VARCHAR(18) NOT NULL,
    customer_material_no VARCHAR(20),
    description VARCHAR(120) NOT NULL,
    hsn_code VARCHAR(8) NOT NULL,
    order_qty DECIMAL(13,3) NOT NULL,
    uom VARCHAR(3) NOT NULL,
    plant CHAR(4) NOT NULL,
    shipping_point CHAR(4) NOT NULL,
    item_category VARCHAR(4) NOT NULL,
    net_price DECIMAL(15,2) NOT NULL,
    net_value DECIMAL(15,2) NOT NULL,
    tax_amount DECIMAL(15,2) NOT NULL,
    gross_value DECIMAL(15,2) NOT NULL,
    CONSTRAINT pk_sd_order_item PRIMARY KEY (so_number, item_no)
);

-- Requested vs confirmed quantities and dates
CREATE TABLE IF NOT EXISTS erp.sd_schedule_line (
    so_number VARCHAR(10) NOT NULL,
    item_no INTEGER NOT NULL,
    schedule_line_no INTEGER NOT NULL,
    requested_date DATE NOT NULL,
    requested_qty DECIMAL(13,3) NOT NULL,
    confirmed_date DATE,
    confirmed_qty DECIMAL(13,3),
    planned_goods_issue_date DATE,
    CONSTRAINT pk_sd_schedule_line PRIMARY KEY (so_number, item_no, schedule_line_no)
);

-- Price and tax conditions per item
CREATE TABLE IF NOT EXISTS erp.sd_pricing_element (
    so_number VARCHAR(10) NOT NULL,
    item_no INTEGER NOT NULL,
    step_no INTEGER NOT NULL,
    condition_type VARCHAR(4) NOT NULL,
    condition_rate DECIMAL(15,2) NOT NULL,
    condition_base DECIMAL(15,2) NOT NULL,
    condition_value DECIMAL(15,2) NOT NULL,
    condition_record_no VARCHAR(12),
    CONSTRAINT pk_sd_pricing_element PRIMARY KEY (so_number, item_no, step_no)
);

-- Missing-data log (empty in the happy flow)
CREATE TABLE IF NOT EXISTS erp.sd_incompletion_log (
    so_number VARCHAR(10) NOT NULL,
    item_no INTEGER NOT NULL,
    field_name VARCHAR(40) NOT NULL,
    status VARCHAR(12) NOT NULL,
    CONSTRAINT pk_sd_incompletion_log PRIMARY KEY (so_number, item_no, field_name)
);

-- Links between preceding and subsequent documents
CREATE TABLE IF NOT EXISTS erp.sd_document_flow (
    preceding_doc VARCHAR(20) NOT NULL,
    preceding_type VARCHAR(12) NOT NULL,
    subsequent_doc VARCHAR(20) NOT NULL,
    subsequent_type VARCHAR(12) NOT NULL,
    CONSTRAINT pk_sd_document_flow PRIMARY KEY (preceding_doc, subsequent_doc)
);

-- Order confirmation outputs
CREATE TABLE IF NOT EXISTS erp.sd_output (
    output_id VARCHAR(20) NOT NULL,
    so_number VARCHAR(10) NOT NULL,
    output_type VARCHAR(20) NOT NULL,
    medium VARCHAR(10) NOT NULL,
    recipient VARCHAR(120) NOT NULL,
    sent_at TIMESTAMP,
    status VARCHAR(12) NOT NULL,
    CONSTRAINT pk_sd_output PRIMARY KEY (output_id)
);

-- ---------------------------------------------------------------
-- SYS15 Supply Planning – Inventory & Available-to-Promise   (schema: erp)
-- ---------------------------------------------------------------

-- Database: atp_db  (Supply Planning – Inventory & Available-to-Promise)

-- ATP by plant and material
CREATE TABLE IF NOT EXISTS erp.atp_stock_snapshot (
    snapshot_ts TIMESTAMP NOT NULL,
    plant CHAR(4) NOT NULL,
    material VARCHAR(18) NOT NULL,
    unrestricted_stock DECIMAL(13,3) NOT NULL,
    reserved_qty DECIMAL(13,3) NOT NULL,
    atp_qty DECIMAL(13,3) NOT NULL,
    uom VARCHAR(3) NOT NULL,
    planned_receipts DECIMAL(13,3) NOT NULL,
    CONSTRAINT pk_atp_stock_snapshot PRIMARY KEY (snapshot_ts, plant, material)
);

-- Transit days by destination state
CREATE TABLE IF NOT EXISTS erp.atp_transit_time (
    destination_state_code CHAR(2) NOT NULL,
    destination_state VARCHAR(40) NOT NULL,
    transit_days INTEGER NOT NULL,
    mode VARCHAR(40) NOT NULL,
    CONSTRAINT pk_atp_transit_time PRIMARY KEY (destination_state_code)
);

-- Availability check per order item
CREATE TABLE IF NOT EXISTS erp.atp_check_result (
    check_id VARCHAR(20) NOT NULL,
    so_number VARCHAR(10) NOT NULL,
    item_no INTEGER NOT NULL,
    plant CHAR(4) NOT NULL,
    material VARCHAR(18) NOT NULL,
    requested_qty DECIMAL(13,3) NOT NULL,
    requested_date DATE NOT NULL,
    atp_before DECIMAL(13,3) NOT NULL,
    confirmed_qty DECIMAL(13,3) NOT NULL,
    planned_goods_issue_date DATE NOT NULL,
    promise_date DATE NOT NULL,
    result VARCHAR(20) NOT NULL,
    CONSTRAINT pk_atp_check_result PRIMARY KEY (check_id)
);

-- Sales order requirement (reduces ATP)
CREATE TABLE IF NOT EXISTS erp.atp_requirement (
    requirement_id VARCHAR(20) NOT NULL,
    so_number VARCHAR(10) NOT NULL,
    item_no INTEGER NOT NULL,
    plant CHAR(4) NOT NULL,
    material VARCHAR(18) NOT NULL,
    quantity DECIMAL(13,3) NOT NULL,
    requirement_date DATE NOT NULL,
    status VARCHAR(12) NOT NULL,
    CONSTRAINT pk_atp_requirement PRIMARY KEY (requirement_id)
);

-- ---------------------------------------------------------------
-- SYS16 DMS – Document Management / Content Repository   (schema: dms)
-- ---------------------------------------------------------------

-- Database: dms_db  (DMS – Document Management / Content Repository)

-- Document types and retention
CREATE TABLE IF NOT EXISTS dms.dms_document_type (
    type_code VARCHAR(10) NOT NULL,
    description VARCHAR(60) NOT NULL,
    package_folder VARCHAR(60),
    retention_years INTEGER NOT NULL,
    CONSTRAINT pk_dms_document_type PRIMARY KEY (type_code)
);

-- Stored document
CREATE TABLE IF NOT EXISTS dms.dms_document (
    document_id VARCHAR(20) NOT NULL,
    type_code VARCHAR(10) NOT NULL,
    file_name VARCHAR(200) NOT NULL,
    mime_type VARCHAR(60) NOT NULL,
    sha256 CHAR(64) UNIQUE,
    storage_uri VARCHAR(300) NOT NULL,
    sender VARCHAR(120),
    received_at TIMESTAMP,
    document_date DATE,
    document_reference VARCHAR(40),
    customer_name VARCHAR(150),
    version INTEGER NOT NULL,
    CONSTRAINT pk_dms_document PRIMARY KEY (document_id)
);

-- Link from document to business objects in other systems
CREATE TABLE IF NOT EXISTS dms.dms_document_link (
    document_id VARCHAR(20) NOT NULL,
    system_code VARCHAR(20) NOT NULL,
    object_type VARCHAR(30) NOT NULL,
    object_key VARCHAR(40) NOT NULL,
    linked_at TIMESTAMP NOT NULL,
    CONSTRAINT pk_dms_document_link PRIMARY KEY (document_id, system_code, object_type, object_key)
);

-- ============================ 3. FOREIGN KEYS =============================

-- Within each application
ALTER TABLE crm.crm_contact DROP CONSTRAINT IF EXISTS fk_crm_contact_1, ADD CONSTRAINT fk_crm_contact_1 FOREIGN KEY (account_id) REFERENCES crm.crm_account (account_id);
ALTER TABLE crm.crm_opportunity DROP CONSTRAINT IF EXISTS fk_crm_opportunity_1, ADD CONSTRAINT fk_crm_opportunity_1 FOREIGN KEY (account_id) REFERENCES crm.crm_account (account_id);
ALTER TABLE crm.crm_customer_setup_request DROP CONSTRAINT IF EXISTS fk_crm_customer_setup_request_1, ADD CONSTRAINT fk_crm_customer_setup_request_1 FOREIGN KEY (account_id) REFERENCES crm.crm_account (account_id);
ALTER TABLE crm.crm_customer_setup_request DROP CONSTRAINT IF EXISTS fk_crm_customer_setup_request_2, ADD CONSTRAINT fk_crm_customer_setup_request_2 FOREIGN KEY (opportunity_id) REFERENCES crm.crm_opportunity (opportunity_id);
ALTER TABLE crm.crm_setup_request_partner DROP CONSTRAINT IF EXISTS fk_crm_setup_request_partner_1, ADD CONSTRAINT fk_crm_setup_request_partner_1 FOREIGN KEY (request_no) REFERENCES crm.crm_customer_setup_request (request_no);
ALTER TABLE crm.crm_setup_request_document DROP CONSTRAINT IF EXISTS fk_crm_setup_request_document_1, ADD CONSTRAINT fk_crm_setup_request_document_1 FOREIGN KEY (request_no) REFERENCES crm.crm_customer_setup_request (request_no);
ALTER TABLE crm.crm_activity DROP CONSTRAINT IF EXISTS fk_crm_activity_1, ADD CONSTRAINT fk_crm_activity_1 FOREIGN KEY (account_id) REFERENCES crm.crm_account (account_id);
ALTER TABLE service_desk.csd_inbound_message DROP CONSTRAINT IF EXISTS fk_csd_inbound_message_1, ADD CONSTRAINT fk_csd_inbound_message_1 FOREIGN KEY (mailbox_id) REFERENCES service_desk.csd_mailbox (mailbox_id);
ALTER TABLE service_desk.csd_inbound_message DROP CONSTRAINT IF EXISTS fk_csd_inbound_message_2, ADD CONSTRAINT fk_csd_inbound_message_2 FOREIGN KEY (case_id) REFERENCES service_desk.csd_case (case_id);
ALTER TABLE service_desk.csd_message_attachment DROP CONSTRAINT IF EXISTS fk_csd_message_attachment_1, ADD CONSTRAINT fk_csd_message_attachment_1 FOREIGN KEY (message_id) REFERENCES service_desk.csd_inbound_message (message_id);
ALTER TABLE service_desk.csd_case_event DROP CONSTRAINT IF EXISTS fk_csd_case_event_1, ADD CONSTRAINT fk_csd_case_event_1 FOREIGN KEY (case_id) REFERENCES service_desk.csd_case (case_id);
ALTER TABLE service_desk.csd_outbound_message DROP CONSTRAINT IF EXISTS fk_csd_outbound_message_1, ADD CONSTRAINT fk_csd_outbound_message_1 FOREIGN KEY (case_id) REFERENCES service_desk.csd_case (case_id);
ALTER TABLE cpq.cpq_quote_line DROP CONSTRAINT IF EXISTS fk_cpq_quote_line_1, ADD CONSTRAINT fk_cpq_quote_line_1 FOREIGN KEY (quote_no) REFERENCES cpq.cpq_quote (quote_no);
ALTER TABLE clm.clm_contract_party DROP CONSTRAINT IF EXISTS fk_clm_contract_party_1, ADD CONSTRAINT fk_clm_contract_party_1 FOREIGN KEY (contract_no) REFERENCES clm.clm_contract (contract_no);
ALTER TABLE clm.clm_contract_signatory DROP CONSTRAINT IF EXISTS fk_clm_contract_signatory_1, ADD CONSTRAINT fk_clm_contract_signatory_1 FOREIGN KEY (contract_no) REFERENCES clm.clm_contract (contract_no);
ALTER TABLE clm.clm_contract_clause DROP CONSTRAINT IF EXISTS fk_clm_contract_clause_1, ADD CONSTRAINT fk_clm_contract_clause_1 FOREIGN KEY (contract_no) REFERENCES clm.clm_contract (contract_no);
ALTER TABLE clm.clm_price_annex_line DROP CONSTRAINT IF EXISTS fk_clm_price_annex_line_1, ADD CONSTRAINT fk_clm_price_annex_line_1 FOREIGN KEY (contract_no) REFERENCES clm.clm_contract (contract_no);
ALTER TABLE clm.clm_delivery_annex DROP CONSTRAINT IF EXISTS fk_clm_delivery_annex_1, ADD CONSTRAINT fk_clm_delivery_annex_1 FOREIGN KEY (contract_no) REFERENCES clm.clm_contract (contract_no);
ALTER TABLE clm.clm_obligation DROP CONSTRAINT IF EXISTS fk_clm_obligation_1, ADD CONSTRAINT fk_clm_obligation_1 FOREIGN KEY (contract_no) REFERENCES clm.clm_contract (contract_no);
ALTER TABLE mdg.mdg_cr_bp_general DROP CONSTRAINT IF EXISTS fk_mdg_cr_bp_general_1, ADD CONSTRAINT fk_mdg_cr_bp_general_1 FOREIGN KEY (cr_no) REFERENCES mdg.mdg_change_request (cr_no);
ALTER TABLE mdg.mdg_cr_address DROP CONSTRAINT IF EXISTS fk_mdg_cr_address_1, ADD CONSTRAINT fk_mdg_cr_address_1 FOREIGN KEY (cr_no) REFERENCES mdg.mdg_change_request (cr_no);
ALTER TABLE mdg.mdg_cr_tax_number DROP CONSTRAINT IF EXISTS fk_mdg_cr_tax_number_1, ADD CONSTRAINT fk_mdg_cr_tax_number_1 FOREIGN KEY (cr_no) REFERENCES mdg.mdg_change_request (cr_no);
ALTER TABLE mdg.mdg_cr_bank DROP CONSTRAINT IF EXISTS fk_mdg_cr_bank_1, ADD CONSTRAINT fk_mdg_cr_bank_1 FOREIGN KEY (cr_no) REFERENCES mdg.mdg_change_request (cr_no);
ALTER TABLE mdg.mdg_cr_contact DROP CONSTRAINT IF EXISTS fk_mdg_cr_contact_1, ADD CONSTRAINT fk_mdg_cr_contact_1 FOREIGN KEY (cr_no) REFERENCES mdg.mdg_change_request (cr_no);
ALTER TABLE mdg.mdg_cr_owner DROP CONSTRAINT IF EXISTS fk_mdg_cr_owner_1, ADD CONSTRAINT fk_mdg_cr_owner_1 FOREIGN KEY (cr_no) REFERENCES mdg.mdg_change_request (cr_no);
ALTER TABLE mdg.mdg_validation_result DROP CONSTRAINT IF EXISTS fk_mdg_validation_result_1, ADD CONSTRAINT fk_mdg_validation_result_1 FOREIGN KEY (cr_no) REFERENCES mdg.mdg_change_request (cr_no);
ALTER TABLE mdg.mdg_audit_log DROP CONSTRAINT IF EXISTS fk_mdg_audit_log_1, ADD CONSTRAINT fk_mdg_audit_log_1 FOREIGN KEY (cr_no) REFERENCES mdg.mdg_change_request (cr_no);
ALTER TABLE compliance.cmp_screened_party DROP CONSTRAINT IF EXISTS fk_cmp_screened_party_1, ADD CONSTRAINT fk_cmp_screened_party_1 FOREIGN KEY (screening_id) REFERENCES compliance.cmp_screening_request (screening_id);
ALTER TABLE compliance.cmp_screened_party DROP CONSTRAINT IF EXISTS fk_cmp_screened_party_2, ADD CONSTRAINT fk_cmp_screened_party_2 FOREIGN KEY (best_match_entry_id) REFERENCES compliance.cmp_watchlist_entry (list_entry_id);
ALTER TABLE erp.erp_bp_address DROP CONSTRAINT IF EXISTS fk_erp_bp_address_1, ADD CONSTRAINT fk_erp_bp_address_1 FOREIGN KEY (bp_number) REFERENCES erp.erp_business_partner (bp_number);
ALTER TABLE erp.erp_bp_tax_number DROP CONSTRAINT IF EXISTS fk_erp_bp_tax_number_1, ADD CONSTRAINT fk_erp_bp_tax_number_1 FOREIGN KEY (bp_number) REFERENCES erp.erp_business_partner (bp_number);
ALTER TABLE erp.erp_bp_bank DROP CONSTRAINT IF EXISTS fk_erp_bp_bank_1, ADD CONSTRAINT fk_erp_bp_bank_1 FOREIGN KEY (bp_number) REFERENCES erp.erp_business_partner (bp_number);
ALTER TABLE erp.erp_bp_contact DROP CONSTRAINT IF EXISTS fk_erp_bp_contact_1, ADD CONSTRAINT fk_erp_bp_contact_1 FOREIGN KEY (bp_number) REFERENCES erp.erp_business_partner (bp_number);
ALTER TABLE erp.erp_customer_company_code DROP CONSTRAINT IF EXISTS fk_erp_customer_company_code_1, ADD CONSTRAINT fk_erp_customer_company_code_1 FOREIGN KEY (bp_number) REFERENCES erp.erp_business_partner (bp_number);
ALTER TABLE erp.erp_customer_sales_area DROP CONSTRAINT IF EXISTS fk_erp_customer_sales_area_1, ADD CONSTRAINT fk_erp_customer_sales_area_1 FOREIGN KEY (bp_number) REFERENCES erp.erp_business_partner (bp_number);
ALTER TABLE erp.erp_partner_function DROP CONSTRAINT IF EXISTS fk_erp_partner_function_1, ADD CONSTRAINT fk_erp_partner_function_1 FOREIGN KEY (bp_number, sales_org, distribution_channel, division) REFERENCES erp.erp_customer_sales_area (bp_number, sales_org, distribution_channel, division);
ALTER TABLE erp.erp_partner_function DROP CONSTRAINT IF EXISTS fk_erp_partner_function_2, ADD CONSTRAINT fk_erp_partner_function_2 FOREIGN KEY (partner_bp_number) REFERENCES erp.erp_business_partner (bp_number);
ALTER TABLE erp.erp_partner_function DROP CONSTRAINT IF EXISTS fk_erp_partner_function_3, ADD CONSTRAINT fk_erp_partner_function_3 FOREIGN KEY (address_id) REFERENCES erp.erp_bp_address (address_id);
ALTER TABLE erp.erp_customer_material_info DROP CONSTRAINT IF EXISTS fk_erp_customer_material_info_1, ADD CONSTRAINT fk_erp_customer_material_info_1 FOREIGN KEY (bp_number) REFERENCES erp.erp_business_partner (bp_number);
ALTER TABLE erp.erp_material DROP CONSTRAINT IF EXISTS fk_erp_material_1, ADD CONSTRAINT fk_erp_material_1 FOREIGN KEY (base_uom) REFERENCES erp.erp_uom (uom);
ALTER TABLE erp.erp_material DROP CONSTRAINT IF EXISTS fk_erp_material_2, ADD CONSTRAINT fk_erp_material_2 FOREIGN KEY (hsn_code) REFERENCES erp.erp_hsn_gst_rate (hsn_code);
ALTER TABLE erp.erp_material_sales DROP CONSTRAINT IF EXISTS fk_erp_material_sales_1, ADD CONSTRAINT fk_erp_material_sales_1 FOREIGN KEY (material) REFERENCES erp.erp_material (material);
ALTER TABLE erp.erp_material_sales DROP CONSTRAINT IF EXISTS fk_erp_material_sales_2, ADD CONSTRAINT fk_erp_material_sales_2 FOREIGN KEY (sales_uom) REFERENCES erp.erp_uom (uom);
ALTER TABLE erp.erp_material_plant DROP CONSTRAINT IF EXISTS fk_erp_material_plant_1, ADD CONSTRAINT fk_erp_material_plant_1 FOREIGN KEY (material) REFERENCES erp.erp_material (material);
ALTER TABLE erp.erp_condition_record DROP CONSTRAINT IF EXISTS fk_erp_condition_record_1, ADD CONSTRAINT fk_erp_condition_record_1 FOREIGN KEY (condition_type) REFERENCES erp.erp_condition_type (condition_type);
ALTER TABLE erp.erp_sales_contract DROP CONSTRAINT IF EXISTS fk_erp_sales_contract_1, ADD CONSTRAINT fk_erp_sales_contract_1 FOREIGN KEY (payment_terms) REFERENCES erp.erp_payment_terms (payment_terms_code);
ALTER TABLE erp.erp_sales_contract DROP CONSTRAINT IF EXISTS fk_erp_sales_contract_2, ADD CONSTRAINT fk_erp_sales_contract_2 FOREIGN KEY (incoterms_code) REFERENCES erp.erp_incoterms (incoterms_code);
ALTER TABLE erp.erp_rebate_agreement DROP CONSTRAINT IF EXISTS fk_erp_rebate_agreement_1, ADD CONSTRAINT fk_erp_rebate_agreement_1 FOREIGN KEY (external_contract_no) REFERENCES erp.erp_sales_contract (external_contract_no);
ALTER TABLE erp.erp_tax_determination DROP CONSTRAINT IF EXISTS fk_erp_tax_determination_1, ADD CONSTRAINT fk_erp_tax_determination_1 FOREIGN KEY (condition_type) REFERENCES erp.erp_condition_type (condition_type);
ALTER TABLE erp.cr_credit_profile DROP CONSTRAINT IF EXISTS fk_cr_credit_profile_1, ADD CONSTRAINT fk_cr_credit_profile_1 FOREIGN KEY (approval_ref) REFERENCES erp.cr_credit_approval (approval_ref);
ALTER TABLE idp.idp_extracted_field DROP CONSTRAINT IF EXISTS fk_idp_extracted_field_1, ADD CONSTRAINT fk_idp_extracted_field_1 FOREIGN KEY (capture_id) REFERENCES idp.idp_document (capture_id);
ALTER TABLE idp.idp_po_header DROP CONSTRAINT IF EXISTS fk_idp_po_header_1, ADD CONSTRAINT fk_idp_po_header_1 FOREIGN KEY (capture_id) REFERENCES idp.idp_document (capture_id);
ALTER TABLE idp.idp_po_line DROP CONSTRAINT IF EXISTS fk_idp_po_line_1, ADD CONSTRAINT fk_idp_po_line_1 FOREIGN KEY (capture_id) REFERENCES idp.idp_po_header (capture_id);
ALTER TABLE integration.int_partner_location_xref DROP CONSTRAINT IF EXISTS fk_int_partner_location_xref_1, ADD CONSTRAINT fk_int_partner_location_xref_1 FOREIGN KEY (partner_id) REFERENCES integration.int_trading_partner (partner_id);
ALTER TABLE integration.int_edi_interchange DROP CONSTRAINT IF EXISTS fk_int_edi_interchange_1, ADD CONSTRAINT fk_int_edi_interchange_1 FOREIGN KEY (partner_id) REFERENCES integration.int_trading_partner (partner_id);
ALTER TABLE integration.int_edi_850_header DROP CONSTRAINT IF EXISTS fk_int_edi_850_header_1, ADD CONSTRAINT fk_int_edi_850_header_1 FOREIGN KEY (interchange_id) REFERENCES integration.int_edi_interchange (interchange_id);
ALTER TABLE integration.int_edi_850_line DROP CONSTRAINT IF EXISTS fk_int_edi_850_line_1, ADD CONSTRAINT fk_int_edi_850_line_1 FOREIGN KEY (transaction_id) REFERENCES integration.int_edi_850_header (transaction_id);
ALTER TABLE oms.oms_order_intake_line DROP CONSTRAINT IF EXISTS fk_oms_order_intake_line_1, ADD CONSTRAINT fk_oms_order_intake_line_1 FOREIGN KEY (intake_id) REFERENCES oms.oms_order_intake (intake_id);
ALTER TABLE oms.oms_validation_check DROP CONSTRAINT IF EXISTS fk_oms_validation_check_1, ADD CONSTRAINT fk_oms_validation_check_1 FOREIGN KEY (intake_id) REFERENCES oms.oms_order_intake (intake_id);
ALTER TABLE oms.oms_validation_check DROP CONSTRAINT IF EXISTS fk_oms_validation_check_2, ADD CONSTRAINT fk_oms_validation_check_2 FOREIGN KEY (rule_code) REFERENCES oms.oms_policy_rule (rule_code);
ALTER TABLE oms.oms_order_status_event DROP CONSTRAINT IF EXISTS fk_oms_order_status_event_1, ADD CONSTRAINT fk_oms_order_status_event_1 FOREIGN KEY (intake_id) REFERENCES oms.oms_order_intake (intake_id);
ALTER TABLE oms.oms_acknowledgement DROP CONSTRAINT IF EXISTS fk_oms_acknowledgement_1, ADD CONSTRAINT fk_oms_acknowledgement_1 FOREIGN KEY (intake_id) REFERENCES oms.oms_order_intake (intake_id);
ALTER TABLE erp.sd_order_partner DROP CONSTRAINT IF EXISTS fk_sd_order_partner_1, ADD CONSTRAINT fk_sd_order_partner_1 FOREIGN KEY (so_number) REFERENCES erp.sd_sales_order (so_number);
ALTER TABLE erp.sd_order_item DROP CONSTRAINT IF EXISTS fk_sd_order_item_1, ADD CONSTRAINT fk_sd_order_item_1 FOREIGN KEY (so_number) REFERENCES erp.sd_sales_order (so_number);
ALTER TABLE erp.sd_schedule_line DROP CONSTRAINT IF EXISTS fk_sd_schedule_line_1, ADD CONSTRAINT fk_sd_schedule_line_1 FOREIGN KEY (so_number, item_no) REFERENCES erp.sd_order_item (so_number, item_no);
ALTER TABLE erp.sd_pricing_element DROP CONSTRAINT IF EXISTS fk_sd_pricing_element_1, ADD CONSTRAINT fk_sd_pricing_element_1 FOREIGN KEY (so_number, item_no) REFERENCES erp.sd_order_item (so_number, item_no);
ALTER TABLE erp.sd_incompletion_log DROP CONSTRAINT IF EXISTS fk_sd_incompletion_log_1, ADD CONSTRAINT fk_sd_incompletion_log_1 FOREIGN KEY (so_number) REFERENCES erp.sd_sales_order (so_number);
ALTER TABLE erp.sd_output DROP CONSTRAINT IF EXISTS fk_sd_output_1, ADD CONSTRAINT fk_sd_output_1 FOREIGN KEY (so_number) REFERENCES erp.sd_sales_order (so_number);
ALTER TABLE dms.dms_document DROP CONSTRAINT IF EXISTS fk_dms_document_1, ADD CONSTRAINT fk_dms_document_1 FOREIGN KEY (type_code) REFERENCES dms.dms_document_type (type_code);
ALTER TABLE dms.dms_document_link DROP CONSTRAINT IF EXISTS fk_dms_document_link_1, ADD CONSTRAINT fk_dms_document_link_1 FOREIGN KEY (document_id) REFERENCES dms.dms_document (document_id);

-- Between ERP modules (same schema, enforced)
ALTER TABLE erp.erp_customer_company_code DROP CONSTRAINT IF EXISTS fk_erp_customer_company_code_x1, ADD CONSTRAINT fk_erp_customer_company_code_x1 FOREIGN KEY (payment_terms) REFERENCES erp.erp_payment_terms (payment_terms_code);
ALTER TABLE erp.erp_customer_material_info DROP CONSTRAINT IF EXISTS fk_erp_customer_material_info_x1, ADD CONSTRAINT fk_erp_customer_material_info_x1 FOREIGN KEY (material) REFERENCES erp.erp_material (material);
ALTER TABLE erp.erp_condition_record DROP CONSTRAINT IF EXISTS fk_erp_condition_record_x1, ADD CONSTRAINT fk_erp_condition_record_x1 FOREIGN KEY (bp_number) REFERENCES erp.erp_business_partner (bp_number);
ALTER TABLE erp.erp_condition_record DROP CONSTRAINT IF EXISTS fk_erp_condition_record_x2, ADD CONSTRAINT fk_erp_condition_record_x2 FOREIGN KEY (material) REFERENCES erp.erp_material (material);
ALTER TABLE erp.erp_sales_contract DROP CONSTRAINT IF EXISTS fk_erp_sales_contract_x1, ADD CONSTRAINT fk_erp_sales_contract_x1 FOREIGN KEY (bp_number) REFERENCES erp.erp_business_partner (bp_number);
ALTER TABLE erp.erp_rebate_agreement DROP CONSTRAINT IF EXISTS fk_erp_rebate_agreement_x1, ADD CONSTRAINT fk_erp_rebate_agreement_x1 FOREIGN KEY (bp_number) REFERENCES erp.erp_business_partner (bp_number);
ALTER TABLE erp.cr_credit_profile DROP CONSTRAINT IF EXISTS fk_cr_credit_profile_x1, ADD CONSTRAINT fk_cr_credit_profile_x1 FOREIGN KEY (bp_number) REFERENCES erp.erp_business_partner (bp_number);
ALTER TABLE erp.cr_exposure_snapshot DROP CONSTRAINT IF EXISTS fk_cr_exposure_snapshot_x1, ADD CONSTRAINT fk_cr_exposure_snapshot_x1 FOREIGN KEY (bp_number) REFERENCES erp.erp_business_partner (bp_number);
ALTER TABLE erp.cr_credit_check_log DROP CONSTRAINT IF EXISTS fk_cr_credit_check_log_x1, ADD CONSTRAINT fk_cr_credit_check_log_x1 FOREIGN KEY (so_number) REFERENCES erp.sd_sales_order (so_number);
ALTER TABLE erp.cr_credit_check_log DROP CONSTRAINT IF EXISTS fk_cr_credit_check_log_x2, ADD CONSTRAINT fk_cr_credit_check_log_x2 FOREIGN KEY (bp_number) REFERENCES erp.erp_business_partner (bp_number);
ALTER TABLE erp.sd_sales_order DROP CONSTRAINT IF EXISTS fk_sd_sales_order_x1, ADD CONSTRAINT fk_sd_sales_order_x1 FOREIGN KEY (sold_to_bp) REFERENCES erp.erp_business_partner (bp_number);
ALTER TABLE erp.sd_sales_order DROP CONSTRAINT IF EXISTS fk_sd_sales_order_x2, ADD CONSTRAINT fk_sd_sales_order_x2 FOREIGN KEY (contract_doc_no) REFERENCES erp.erp_sales_contract (contract_doc_no);
ALTER TABLE erp.sd_order_partner DROP CONSTRAINT IF EXISTS fk_sd_order_partner_x1, ADD CONSTRAINT fk_sd_order_partner_x1 FOREIGN KEY (bp_number) REFERENCES erp.erp_business_partner (bp_number);
ALTER TABLE erp.sd_order_item DROP CONSTRAINT IF EXISTS fk_sd_order_item_x1, ADD CONSTRAINT fk_sd_order_item_x1 FOREIGN KEY (material) REFERENCES erp.erp_material (material);
ALTER TABLE erp.sd_pricing_element DROP CONSTRAINT IF EXISTS fk_sd_pricing_element_x1, ADD CONSTRAINT fk_sd_pricing_element_x1 FOREIGN KEY (condition_type) REFERENCES erp.erp_condition_type (condition_type);
ALTER TABLE erp.sd_pricing_element DROP CONSTRAINT IF EXISTS fk_sd_pricing_element_x2, ADD CONSTRAINT fk_sd_pricing_element_x2 FOREIGN KEY (condition_record_no) REFERENCES erp.erp_condition_record (condition_record_no);
ALTER TABLE erp.atp_stock_snapshot DROP CONSTRAINT IF EXISTS fk_atp_stock_snapshot_x1, ADD CONSTRAINT fk_atp_stock_snapshot_x1 FOREIGN KEY (material) REFERENCES erp.erp_material (material);
ALTER TABLE erp.atp_check_result DROP CONSTRAINT IF EXISTS fk_atp_check_result_x1, ADD CONSTRAINT fk_atp_check_result_x1 FOREIGN KEY (so_number) REFERENCES erp.sd_sales_order (so_number);
ALTER TABLE erp.atp_requirement DROP CONSTRAINT IF EXISTS fk_atp_requirement_x1, ADD CONSTRAINT fk_atp_requirement_x1 FOREIGN KEY (so_number) REFERENCES erp.sd_sales_order (so_number);

-- =============================== 4. COMMENTS ==============================
COMMENT ON TABLE crm.crm_account IS 'SYS01 CRM – Sales & Account Management – Prospect / customer account (one per legal entity)';
COMMENT ON COLUMN crm.crm_account.account_id IS 'CRM account ID (system-assigned) | Source: SYS';
COMMENT ON COLUMN crm.crm_account.account_name IS 'Legal name as provided by the customer | Source: CSR §2';
COMMENT ON COLUMN crm.crm_account.trade_name IS 'Trade name | Source: CIF §1';
COMMENT ON COLUMN crm.crm_account.constitution IS 'Legal constitution | Source: CSR §2';
COMMENT ON COLUMN crm.crm_account.cin IS 'Corporate Identity Number | Source: CSR §2';
COMMENT ON COLUMN crm.crm_account.pan IS 'Permanent Account Number | Source: CSR §2';
COMMENT ON COLUMN crm.crm_account.gstin_registered_office IS 'GSTIN of registered office | Source: CSR §2';
COMMENT ON COLUMN crm.crm_account.industry IS 'Industry description | Source: CSR §2';
COMMENT ON COLUMN crm.crm_account.website IS 'Website | Source: CSR §2';
COMMENT ON COLUMN crm.crm_account.registered_address IS 'Registered office address | Source: CSR §2';
COMMENT ON COLUMN crm.crm_account.state_code IS 'GST state code of registered office | Source: CSR §2';
COMMENT ON COLUMN crm.crm_account.account_owner IS 'Key account manager | Source: CSR §1';
COMMENT ON COLUMN crm.crm_account.company_code IS 'Seller company code | Source: CSR §1';
COMMENT ON COLUMN crm.crm_account.sales_org IS 'Sales organisation | Source: CSR §1';
COMMENT ON COLUMN crm.crm_account.distribution_channel IS 'Distribution channel | Source: CSR §1';
COMMENT ON COLUMN crm.crm_account.division IS 'Division | Source: CSR §1';
COMMENT ON COLUMN crm.crm_account.preferred_order_channel IS 'EMAIL_PDF or EDI_850 | Source: CSR §3';
COMMENT ON COLUMN crm.crm_account.account_status IS 'Prospect → Customer once ERP number is received | Source: SYS';
COMMENT ON COLUMN crm.crm_account.erp_bp_number IS 'ERP customer number written back after creation | Source: SYS';
COMMENT ON COLUMN crm.crm_account.created_at IS 'Record creation timestamp | Source: SYS';
COMMENT ON TABLE crm.crm_contact IS 'SYS01 CRM – Sales & Account Management – Customer contact persons';
COMMENT ON COLUMN crm.crm_contact.contact_id IS 'Contact ID | Source: SYS';
COMMENT ON COLUMN crm.crm_contact.account_id IS 'Parent account | Source: SYS';
COMMENT ON COLUMN crm.crm_contact.contact_function IS 'Purchasing, Accounts payable, Authorised signatory | Source: CIF §6';
COMMENT ON COLUMN crm.crm_contact.full_name IS 'Contact name | Source: CIF §6';
COMMENT ON COLUMN crm.crm_contact.designation IS 'Job title | Source: CIF §6';
COMMENT ON COLUMN crm.crm_contact.email IS 'Email | Source: CIF §6';
COMMENT ON COLUMN crm.crm_contact.phone IS 'Phone | Source: CIF §6';
COMMENT ON COLUMN crm.crm_contact.is_order_contact IS 'Receives order acknowledgements | Source: DER';
COMMENT ON TABLE crm.crm_opportunity IS 'SYS01 CRM – Sales & Account Management – Sales opportunity behind the new account';
COMMENT ON COLUMN crm.crm_opportunity.opportunity_id IS 'Opportunity ID | Source: CSR hdr';
COMMENT ON COLUMN crm.crm_opportunity.account_id IS 'Account | Source: SYS';
COMMENT ON COLUMN crm.crm_opportunity.expected_annual_value IS 'Expected business in first contract year (INR) | Source: CSR §3';
COMMENT ON COLUMN crm.crm_opportunity.products_of_interest IS 'Products of interest | Source: CSR §3';
COMMENT ON COLUMN crm.crm_opportunity.quotation_no IS 'Winning quotation | Source: QT hdr';
COMMENT ON COLUMN crm.crm_opportunity.contract_no IS 'Resulting supply agreement | Source: SA hdr';
COMMENT ON COLUMN crm.crm_opportunity.stage IS 'Opportunity stage | Source: SYS';
COMMENT ON COLUMN crm.crm_opportunity.owner IS 'Opportunity owner | Source: CSR §1';
COMMENT ON TABLE crm.crm_customer_setup_request IS 'SYS01 CRM – Sales & Account Management – Customer set-up request raised by Sales for the master-data team';
COMMENT ON COLUMN crm.crm_customer_setup_request.request_no IS 'Set-up request number | Source: CSR hdr';
COMMENT ON COLUMN crm.crm_customer_setup_request.account_id IS 'Account | Source: SYS';
COMMENT ON COLUMN crm.crm_customer_setup_request.opportunity_id IS 'Originating opportunity | Source: CSR hdr';
COMMENT ON COLUMN crm.crm_customer_setup_request.request_type IS 'New customer / change | Source: CSR hdr';
COMMENT ON COLUMN crm.crm_customer_setup_request.request_date IS 'Request date | Source: CSR hdr';
COMMENT ON COLUMN crm.crm_customer_setup_request.requested_by IS 'Requester (Sales) | Source: CSR §1';
COMMENT ON COLUMN crm.crm_customer_setup_request.requester_email IS 'Requester email | Source: CSR §1';
COMMENT ON COLUMN crm.crm_customer_setup_request.requested_payment_terms IS 'Requested payment terms | Source: CSR §3';
COMMENT ON COLUMN crm.crm_customer_setup_request.requested_incoterms IS 'Requested Incoterms and place | Source: CSR §3';
COMMENT ON COLUMN crm.crm_customer_setup_request.requested_credit_limit IS 'Requested credit limit (INR) | Source: CSR §3';
COMMENT ON COLUMN crm.crm_customer_setup_request.commercial_basis IS 'Commercial basis | Source: CSR §3';
COMMENT ON COLUMN crm.crm_customer_setup_request.status IS 'Submitted / In MDG / Completed | Source: SYS';
COMMENT ON COLUMN crm.crm_customer_setup_request.mdg_cr_no IS 'Linked MDG change request | Source: SYS';
COMMENT ON TABLE crm.crm_setup_request_partner IS 'SYS01 CRM – Sales & Account Management – Partner roles requested in the set-up request';
COMMENT ON COLUMN crm.crm_setup_request_partner.request_no IS 'Set-up request | Source: CSR hdr';
COMMENT ON COLUMN crm.crm_setup_request_partner.partner_role IS 'Sold-to / Ship-to / Bill-to / Payer | Source: CSR §4';
COMMENT ON COLUMN crm.crm_setup_request_partner.party_name IS 'Party name | Source: CSR §4';
COMMENT ON COLUMN crm.crm_setup_request_partner.address IS 'Address | Source: CSR §4';
COMMENT ON COLUMN crm.crm_setup_request_partner.gstin IS 'GSTIN for this role | Source: CSR §4';
COMMENT ON TABLE crm.crm_setup_request_document IS 'SYS01 CRM – Sales & Account Management – Checklist of account-opening documents attached to the request';
COMMENT ON COLUMN crm.crm_setup_request_document.request_no IS 'Set-up request | Source: CSR hdr';
COMMENT ON COLUMN crm.crm_setup_request_document.doc_seq IS 'Sequence | Source: SYS';
COMMENT ON COLUMN crm.crm_setup_request_document.document_type IS 'CIF, certificate of incorporation, GST certificate, bank letter | Source: CSR checklist / EML-ON';
COMMENT ON COLUMN crm.crm_setup_request_document.file_name IS 'Attachment file name | Source: EML-ON attachment';
COMMENT ON COLUMN crm.crm_setup_request_document.received_date IS 'Date received | Source: EML-ON';
COMMENT ON COLUMN crm.crm_setup_request_document.dms_document_id IS 'Stored document in DMS | Source: SYS';
COMMENT ON TABLE crm.crm_activity IS 'SYS01 CRM – Sales & Account Management – Customer interactions (onboarding email, order acknowledgement)';
COMMENT ON COLUMN crm.crm_activity.activity_id IS 'Activity ID | Source: SYS';
COMMENT ON COLUMN crm.crm_activity.account_id IS 'Account | Source: SYS';
COMMENT ON COLUMN crm.crm_activity.activity_type IS 'Email in / email out / EDI 855 | Source: SYS';
COMMENT ON COLUMN crm.crm_activity.direction IS 'Inbound / Outbound | Source: SYS';
COMMENT ON COLUMN crm.crm_activity.subject IS 'Subject | Source: EML-PO / SYS';
COMMENT ON COLUMN crm.crm_activity.activity_ts IS 'Date and time | Source: SYS';
COMMENT ON COLUMN crm.crm_activity.related_reference IS 'PO, SO or request reference | Source: SYS';
COMMENT ON TABLE service_desk.csd_mailbox IS 'SYS02 Customer Service Desk – Shared Mailbox & Case Management – Monitored shared mailboxes';
COMMENT ON COLUMN service_desk.csd_mailbox.mailbox_id IS 'Mailbox ID | Source: CFG';
COMMENT ON COLUMN service_desk.csd_mailbox.email_address IS 'Mailbox address | Source: EML-PO To';
COMMENT ON COLUMN service_desk.csd_mailbox.purpose IS 'Purpose | Source: CFG';
COMMENT ON COLUMN service_desk.csd_mailbox.owning_team IS 'Team | Source: CFG';
COMMENT ON TABLE service_desk.csd_inbound_message IS 'SYS02 Customer Service Desk – Shared Mailbox & Case Management – Inbound customer emails';
COMMENT ON COLUMN service_desk.csd_inbound_message.message_id IS 'RFC 5322 Message-ID | Source: EML Message-ID';
COMMENT ON COLUMN service_desk.csd_inbound_message.mailbox_id IS 'Receiving mailbox | Source: SYS';
COMMENT ON COLUMN service_desk.csd_inbound_message.from_name IS 'Sender name | Source: EML From';
COMMENT ON COLUMN service_desk.csd_inbound_message.from_address IS 'Sender address | Source: EML From';
COMMENT ON COLUMN service_desk.csd_inbound_message.to_address IS 'Recipients | Source: EML To';
COMMENT ON COLUMN service_desk.csd_inbound_message.cc_address IS 'Copy recipients | Source: EML Cc';
COMMENT ON COLUMN service_desk.csd_inbound_message.subject IS 'Subject | Source: EML Subject';
COMMENT ON COLUMN service_desk.csd_inbound_message.received_at IS 'Received timestamp (IST) | Source: EML Date';
COMMENT ON COLUMN service_desk.csd_inbound_message.body_text IS 'Plain-text body | Source: EML body';
COMMENT ON COLUMN service_desk.csd_inbound_message.attachment_count IS 'Number of attachments | Source: EML';
COMMENT ON COLUMN service_desk.csd_inbound_message.classification IS 'PURCHASE_ORDER / ONBOARDING_DOCUMENTS | Source: DER';
COMMENT ON COLUMN service_desk.csd_inbound_message.case_id IS 'Case opened from the email | Source: SYS';
COMMENT ON TABLE service_desk.csd_message_attachment IS 'SYS02 Customer Service Desk – Shared Mailbox & Case Management – Email attachments';
COMMENT ON COLUMN service_desk.csd_message_attachment.attachment_id IS 'Attachment ID | Source: SYS';
COMMENT ON COLUMN service_desk.csd_message_attachment.message_id IS 'Parent message | Source: EML';
COMMENT ON COLUMN service_desk.csd_message_attachment.file_name IS 'File name | Source: EML attachment';
COMMENT ON COLUMN service_desk.csd_message_attachment.mime_type IS 'MIME type | Source: EML attachment';
COMMENT ON COLUMN service_desk.csd_message_attachment.size_bytes IS 'Size in bytes | Source: SYS';
COMMENT ON COLUMN service_desk.csd_message_attachment.sha256 IS 'Content hash for de-duplication | Source: SYS';
COMMENT ON COLUMN service_desk.csd_message_attachment.dms_document_id IS 'Stored document | Source: SYS';
COMMENT ON TABLE service_desk.csd_case IS 'SYS02 Customer Service Desk – Shared Mailbox & Case Management – Service case per onboarding pack or purchase order';
COMMENT ON COLUMN service_desk.csd_case.case_id IS 'Case ID | Source: SYS';
COMMENT ON COLUMN service_desk.csd_case.case_type IS 'Customer onboarding / New order | Source: DER';
COMMENT ON COLUMN service_desk.csd_case.customer_name IS 'Customer | Source: EML / PO';
COMMENT ON COLUMN service_desk.csd_case.crm_account_id IS 'CRM account | Source: SYS';
COMMENT ON COLUMN service_desk.csd_case.business_reference IS 'PO number or set-up request number | Source: PO / CSR';
COMMENT ON COLUMN service_desk.csd_case.opened_at IS 'Opened | Source: EML Date';
COMMENT ON COLUMN service_desk.csd_case.sla_due_at IS 'Acknowledge within 1 business hour | Source: POL Acknowledgement SLA';
COMMENT ON COLUMN service_desk.csd_case.assigned_team IS 'Team | Source: CFG';
COMMENT ON COLUMN service_desk.csd_case.status IS 'Open / In progress / Closed | Source: SYS';
COMMENT ON COLUMN service_desk.csd_case.closed_at IS 'Closed | Source: SYS';
COMMENT ON TABLE service_desk.csd_case_event IS 'SYS02 Customer Service Desk – Shared Mailbox & Case Management – Case history';
COMMENT ON COLUMN service_desk.csd_case_event.event_id IS 'Event ID | Source: SYS';
COMMENT ON COLUMN service_desk.csd_case_event.case_id IS 'Case | Source: SYS';
COMMENT ON COLUMN service_desk.csd_case_event.event_ts IS 'Timestamp | Source: SYS';
COMMENT ON COLUMN service_desk.csd_case_event.event_type IS 'Event | Source: SYS';
COMMENT ON COLUMN service_desk.csd_case_event.performed_by IS 'User or bot | Source: SYS';
COMMENT ON TABLE service_desk.csd_outbound_message IS 'SYS02 Customer Service Desk – Shared Mailbox & Case Management – Outbound acknowledgement emails';
COMMENT ON COLUMN service_desk.csd_outbound_message.out_message_id IS 'Message-ID | Source: SYS';
COMMENT ON COLUMN service_desk.csd_outbound_message.case_id IS 'Case | Source: SYS';
COMMENT ON COLUMN service_desk.csd_outbound_message.to_address IS 'Recipient (PO sender / order contact) | Source: CIF §6 / PO';
COMMENT ON COLUMN service_desk.csd_outbound_message.subject IS 'Subject | Source: SYS';
COMMENT ON COLUMN service_desk.csd_outbound_message.sent_at IS 'Sent (must be ≤ SLA) | Source: SYS';
COMMENT ON COLUMN service_desk.csd_outbound_message.attachment_file IS 'Order confirmation PDF | Source: SYS';
COMMENT ON COLUMN service_desk.csd_outbound_message.erp_so_number IS 'Sales order | Source: SYS';
COMMENT ON TABLE cpq.cpq_quote IS 'SYS03 CPQ – Configure, Price, Quote – Quotation header';
COMMENT ON COLUMN cpq.cpq_quote.quote_no IS 'Quotation number | Source: QT hdr';
COMMENT ON COLUMN cpq.cpq_quote.quote_date IS 'Quotation date | Source: QT hdr';
COMMENT ON COLUMN cpq.cpq_quote.valid_until IS 'Validity | Source: QT hdr';
COMMENT ON COLUMN cpq.cpq_quote.opportunity_id IS 'Opportunity | Source: QT hdr';
COMMENT ON COLUMN cpq.cpq_quote.customer_name IS 'Customer | Source: QT hdr';
COMMENT ON COLUMN cpq.cpq_quote.customer_gstin IS 'Customer GSTIN | Source: QT hdr';
COMMENT ON COLUMN cpq.cpq_quote.attention_contact IS 'Addressed to | Source: QT hdr';
COMMENT ON COLUMN cpq.cpq_quote.sales_contact IS 'Our contact | Source: QT hdr';
COMMENT ON COLUMN cpq.cpq_quote.currency IS 'Currency | Source: QT';
COMMENT ON COLUMN cpq.cpq_quote.discount_pct IS 'Contract discount on list price | Source: QT terms';
COMMENT ON COLUMN cpq.cpq_quote.payment_terms IS 'Payment terms | Source: QT terms';
COMMENT ON COLUMN cpq.cpq_quote.incoterms_text IS 'Delivery terms | Source: QT terms';
COMMENT ON COLUMN cpq.cpq_quote.lead_time_text IS 'Lead time | Source: QT terms';
COMMENT ON COLUMN cpq.cpq_quote.total_net IS 'Total excl. GST | Source: QT total';
COMMENT ON COLUMN cpq.cpq_quote.status IS 'Draft / Sent / Accepted | Source: SYS';
COMMENT ON TABLE cpq.cpq_quote_line IS 'SYS03 CPQ – Configure, Price, Quote – Quotation lines';
COMMENT ON COLUMN cpq.cpq_quote_line.quote_no IS 'Quotation | Source: QT hdr';
COMMENT ON COLUMN cpq.cpq_quote_line.line_no IS 'Line | Source: QT line';
COMMENT ON COLUMN cpq.cpq_quote_line.material IS 'Aurevo material | Source: QT line';
COMMENT ON COLUMN cpq.cpq_quote_line.description IS 'Description | Source: QT line';
COMMENT ON COLUMN cpq.cpq_quote_line.hsn_code IS 'HSN code | Source: QT line';
COMMENT ON COLUMN cpq.cpq_quote_line.quantity IS 'Indicative quantity | Source: QT line';
COMMENT ON COLUMN cpq.cpq_quote_line.uom IS 'Unit | Source: QT line';
COMMENT ON COLUMN cpq.cpq_quote_line.list_price IS 'List price | Source: QT line / PL';
COMMENT ON COLUMN cpq.cpq_quote_line.discount_pct IS 'Discount | Source: QT line';
COMMENT ON COLUMN cpq.cpq_quote_line.net_price IS 'Net price = list × (1 − discount) | Source: QT line';
COMMENT ON COLUMN cpq.cpq_quote_line.line_amount IS 'Quantity × net price | Source: QT line';
COMMENT ON TABLE clm.clm_contract IS 'SYS04 CLM – Contract Lifecycle Management – Contract header';
COMMENT ON COLUMN clm.clm_contract.contract_no IS 'Agreement number | Source: SA hdr';
COMMENT ON COLUMN clm.clm_contract.contract_type IS 'Type | Source: SA title';
COMMENT ON COLUMN clm.clm_contract.quotation_ref IS 'Based on quotation | Source: SA hdr';
COMMENT ON COLUMN clm.clm_contract.customer_legal_name IS 'Customer | Source: SA parties';
COMMENT ON COLUMN clm.clm_contract.customer_cin IS 'Customer CIN | Source: SA parties';
COMMENT ON COLUMN clm.clm_contract.customer_gstin IS 'Customer GSTIN | Source: SA parties';
COMMENT ON COLUMN clm.clm_contract.effective_from IS 'Start of term | Source: SA cl.2';
COMMENT ON COLUMN clm.clm_contract.valid_to IS 'End of term | Source: SA cl.2';
COMMENT ON COLUMN clm.clm_contract.signed_date IS 'Date fully signed | Source: SA signatures';
COMMENT ON COLUMN clm.clm_contract.currency IS 'Currency | Source: SA Annex A';
COMMENT ON COLUMN clm.clm_contract.discount_pct IS 'Contract discount on list price | Source: SA cl.3';
COMMENT ON COLUMN clm.clm_contract.payment_terms_code IS 'Payment terms code derived from clause text | Source: SA cl.6 (DER)';
COMMENT ON COLUMN clm.clm_contract.payment_terms_text IS 'Clause text | Source: SA cl.6';
COMMENT ON COLUMN clm.clm_contract.incoterms_code IS 'Incoterms code | Source: SA cl.5';
COMMENT ON COLUMN clm.clm_contract.incoterms_place IS 'Named place | Source: SA cl.5';
COMMENT ON COLUMN clm.clm_contract.incoterms_version IS 'Incoterms version | Source: SA cl.5';
COMMENT ON COLUMN clm.clm_contract.order_channel IS 'Agreed order channel | Source: SA cl.4';
COMMENT ON COLUMN clm.clm_contract.governing_law IS 'Governing law / jurisdiction | Source: SA cl.14';
COMMENT ON COLUMN clm.clm_contract.status IS 'Draft / Signed / Active / Expired | Source: SYS';
COMMENT ON TABLE clm.clm_contract_party IS 'SYS04 CLM – Contract Lifecycle Management – Contracting parties';
COMMENT ON COLUMN clm.clm_contract_party.contract_no IS 'Contract | Source: SA hdr';
COMMENT ON COLUMN clm.clm_contract_party.party_role IS 'Supplier / Customer | Source: SA parties';
COMMENT ON COLUMN clm.clm_contract_party.legal_name IS 'Legal name | Source: SA parties';
COMMENT ON COLUMN clm.clm_contract_party.address IS 'Address | Source: SA parties';
COMMENT ON COLUMN clm.clm_contract_party.cin IS 'CIN | Source: SA parties';
COMMENT ON COLUMN clm.clm_contract_party.gstin IS 'GSTIN | Source: SA parties';
COMMENT ON TABLE clm.clm_contract_signatory IS 'SYS04 CLM – Contract Lifecycle Management – Authorised signatories';
COMMENT ON COLUMN clm.clm_contract_signatory.contract_no IS 'Contract | Source: SA hdr';
COMMENT ON COLUMN clm.clm_contract_signatory.party_role IS 'Supplier / Customer | Source: SA signatures';
COMMENT ON COLUMN clm.clm_contract_signatory.signatory_name IS 'Signatory | Source: SA signatures';
COMMENT ON COLUMN clm.clm_contract_signatory.designation IS 'Designation | Source: SA signatures';
COMMENT ON COLUMN clm.clm_contract_signatory.signed_place IS 'Place | Source: SA signatures';
COMMENT ON COLUMN clm.clm_contract_signatory.signed_date IS 'Date | Source: SA signatures';
COMMENT ON TABLE clm.clm_contract_clause IS 'SYS04 CLM – Contract Lifecycle Management – Clauses (scope, term, prices, ordering, delivery, payment, rebate, warranty …)';
COMMENT ON COLUMN clm.clm_contract_clause.contract_no IS 'Contract | Source: SA hdr';
COMMENT ON COLUMN clm.clm_contract_clause.clause_no IS 'Clause number | Source: SA clauses';
COMMENT ON COLUMN clm.clm_contract_clause.clause_title IS 'Title | Source: SA clauses';
COMMENT ON COLUMN clm.clm_contract_clause.clause_category IS 'Classification used for extraction | Source: DER';
COMMENT ON COLUMN clm.clm_contract_clause.clause_text IS 'Clause text | Source: SA clauses';
COMMENT ON COLUMN clm.clm_contract_clause.is_standard IS 'Standard term (no extra approval) | Source: POL Payment_Terms';
COMMENT ON TABLE clm.clm_price_annex_line IS 'SYS04 CLM – Contract Lifecycle Management – Annex A – products, contract prices and customer item codes';
COMMENT ON COLUMN clm.clm_price_annex_line.contract_no IS 'Contract | Source: SA Annex A';
COMMENT ON COLUMN clm.clm_price_annex_line.customer_item_code IS 'Customer''s item code | Source: SA Annex A';
COMMENT ON COLUMN clm.clm_price_annex_line.material IS 'Aurevo material | Source: SA Annex A';
COMMENT ON COLUMN clm.clm_price_annex_line.description IS 'Description | Source: SA Annex A';
COMMENT ON COLUMN clm.clm_price_annex_line.hsn_code IS 'HSN | Source: SA Annex A';
COMMENT ON COLUMN clm.clm_price_annex_line.uom IS 'Unit | Source: SA Annex A';
COMMENT ON COLUMN clm.clm_price_annex_line.list_price IS 'List price | Source: SA Annex A';
COMMENT ON COLUMN clm.clm_price_annex_line.discount_pct IS 'Discount | Source: SA Annex A';
COMMENT ON COLUMN clm.clm_price_annex_line.contract_price IS 'Contract price excl. GST | Source: SA Annex A';
COMMENT ON COLUMN clm.clm_price_annex_line.gst_rate_pct IS 'GST rate | Source: SA Annex A';
COMMENT ON COLUMN clm.clm_price_annex_line.valid_from IS 'Valid from | Source: SA Annex A';
COMMENT ON COLUMN clm.clm_price_annex_line.valid_to IS 'Valid to | Source: SA Annex A';
COMMENT ON TABLE clm.clm_delivery_annex IS 'SYS04 CLM – Contract Lifecycle Management – Annex B – delivery / billing addresses and contacts';
COMMENT ON COLUMN clm.clm_delivery_annex.contract_no IS 'Contract | Source: SA Annex B';
COMMENT ON COLUMN clm.clm_delivery_annex.role IS 'Ship-to / Bill-to-payer / Ordering contact / AP contact | Source: SA Annex B';
COMMENT ON COLUMN clm.clm_delivery_annex.address_or_contact IS 'Address or contact details | Source: SA Annex B';
COMMENT ON COLUMN clm.clm_delivery_annex.gstin IS 'GSTIN | Source: SA Annex B';
COMMENT ON TABLE clm.clm_obligation IS 'SYS04 CLM – Contract Lifecycle Management – Trackable obligations (rebate, warranty, acknowledgement)';
COMMENT ON COLUMN clm.clm_obligation.obligation_id IS 'Obligation ID | Source: SYS';
COMMENT ON COLUMN clm.clm_obligation.contract_no IS 'Contract | Source: SA hdr';
COMMENT ON COLUMN clm.clm_obligation.obligation_type IS 'Rebate / Warranty / Order acknowledgement | Source: SA cl.4/8/9';
COMMENT ON COLUMN clm.clm_obligation.description IS 'Description | Source: SA';
COMMENT ON COLUMN clm.clm_obligation.threshold_amount IS 'Rebate threshold (null if no rebate) | Source: SA cl.8';
COMMENT ON COLUMN clm.clm_obligation.rate_pct IS 'Rebate rate | Source: SA cl.8';
COMMENT ON COLUMN clm.clm_obligation.duration_months IS 'Warranty months (if applicable) | Source: SA cl.9';
COMMENT ON TABLE mdg.mdg_change_request IS 'SYS05 MDG – Master Data Governance (customer change requests) – Customer creation change request with maker-checker';
COMMENT ON COLUMN mdg.mdg_change_request.cr_no IS 'Change request number | Source: SYS';
COMMENT ON COLUMN mdg.mdg_change_request.cr_type IS 'Create / change | Source: CSR hdr';
COMMENT ON COLUMN mdg.mdg_change_request.source_request_no IS 'Originating set-up request | Source: CSR hdr';
COMMENT ON COLUMN mdg.mdg_change_request.maker_user IS 'Person who prepared the CR | Source: SYS';
COMMENT ON COLUMN mdg.mdg_change_request.created_at IS 'Created | Source: SYS';
COMMENT ON COLUMN mdg.mdg_change_request.checker_user IS 'Approver (must differ from maker) | Source: SYS';
COMMENT ON COLUMN mdg.mdg_change_request.approved_at IS 'Approved | Source: SYS';
COMMENT ON COLUMN mdg.mdg_change_request.status IS 'Draft / Validated / Approved / Replicated | Source: SYS';
COMMENT ON COLUMN mdg.mdg_change_request.erp_bp_number IS 'BP number created in ERP | Source: SYS';
COMMENT ON TABLE mdg.mdg_cr_bp_general IS 'SYS05 MDG – Master Data Governance (customer change requests) – Staged legal-entity data extracted from the documents';
COMMENT ON COLUMN mdg.mdg_cr_bp_general.cr_no IS 'Change request | Source: SYS';
COMMENT ON COLUMN mdg.mdg_cr_bp_general.legal_name IS 'Legal name | Source: CIF §1 / COI';
COMMENT ON COLUMN mdg.mdg_cr_bp_general.trade_name IS 'Trade name | Source: CIF §1 / GSTC';
COMMENT ON COLUMN mdg.mdg_cr_bp_general.constitution IS 'Constitution | Source: CIF §1 / GSTC';
COMMENT ON COLUMN mdg.mdg_cr_bp_general.incorporation_date IS 'Date of incorporation | Source: CIF §1 / COI';
COMMENT ON COLUMN mdg.mdg_cr_bp_general.cin IS 'CIN | Source: CIF §1 / COI';
COMMENT ON COLUMN mdg.mdg_cr_bp_general.roc IS 'Registrar of Companies | Source: COI';
COMMENT ON COLUMN mdg.mdg_cr_bp_general.pan IS 'PAN | Source: CIF §4 / COI';
COMMENT ON COLUMN mdg.mdg_cr_bp_general.tan IS 'TAN (TDS deductor) | Source: CIF §4';
COMMENT ON COLUMN mdg.mdg_cr_bp_general.industry IS 'Industry | Source: CIF §1';
COMMENT ON COLUMN mdg.mdg_cr_bp_general.website IS 'Website | Source: CIF §1';
COMMENT ON COLUMN mdg.mdg_cr_bp_general.msme_status IS 'MSME (Udyam) status | Source: CIF §1';
COMMENT ON COLUMN mdg.mdg_cr_bp_general.listed_company IS 'Listed company | Source: CIF §1';
COMMENT ON COLUMN mdg.mdg_cr_bp_general.order_channel IS 'Ordering preference | Source: CIF §8';
COMMENT ON COLUMN mdg.mdg_cr_bp_general.invoice_delivery_email IS 'e-invoice recipient | Source: CIF §8';
COMMENT ON COLUMN mdg.mdg_cr_bp_general.our_vendor_code_at_customer IS 'Aurevo''s vendor code in customer''s system | Source: CIF §8';
COMMENT ON COLUMN mdg.mdg_cr_bp_general.requested_payment_terms IS 'Requested terms | Source: CIF §8';
COMMENT ON COLUMN mdg.mdg_cr_bp_general.requested_incoterms IS 'Requested Incoterms | Source: CIF §8';
COMMENT ON COLUMN mdg.mdg_cr_bp_general.cif_signed_by IS 'Authorised signatory on the form | Source: CIF §9';
COMMENT ON COLUMN mdg.mdg_cr_bp_general.cif_signed_date IS 'Form date | Source: CIF §9';
COMMENT ON TABLE mdg.mdg_cr_address IS 'SYS05 MDG – Master Data Governance (customer change requests) – Staged addresses per partner role';
COMMENT ON COLUMN mdg.mdg_cr_address.cr_no IS 'Change request | Source: SYS';
COMMENT ON COLUMN mdg.mdg_cr_address.partner_role IS 'Sold-to / Ship-to / Bill-to / Payer | Source: CIF §2–3';
COMMENT ON COLUMN mdg.mdg_cr_address.street IS 'Street | Source: CIF §3';
COMMENT ON COLUMN mdg.mdg_cr_address.locality IS 'Locality | Source: CIF §3';
COMMENT ON COLUMN mdg.mdg_cr_address.city IS 'City | Source: CIF §3';
COMMENT ON COLUMN mdg.mdg_cr_address.postal_code IS 'PIN code | Source: CIF §3';
COMMENT ON COLUMN mdg.mdg_cr_address.state_code IS 'GST state code | Source: CIF §3';
COMMENT ON COLUMN mdg.mdg_cr_address.country IS 'Country | Source: CIF §3';
COMMENT ON COLUMN mdg.mdg_cr_address.gstin IS 'GSTIN for this address | Source: CIF §3';
COMMENT ON COLUMN mdg.mdg_cr_address.contact IS 'Contact at this address | Source: CIF §3';
COMMENT ON TABLE mdg.mdg_cr_tax_number IS 'SYS05 MDG – Master Data Governance (customer change requests) – Staged tax numbers';
COMMENT ON COLUMN mdg.mdg_cr_tax_number.cr_no IS 'Change request | Source: SYS';
COMMENT ON COLUMN mdg.mdg_cr_tax_number.tax_type IS 'PAN / GSTIN / TAN | Source: CIF §4';
COMMENT ON COLUMN mdg.mdg_cr_tax_number.tax_number IS 'Number | Source: CIF §4 / GSTC';
COMMENT ON COLUMN mdg.mdg_cr_tax_number.state_code IS 'State (GSTIN only) | Source: CIF §4 / GSTC';
COMMENT ON COLUMN mdg.mdg_cr_tax_number.registration_type IS 'Registration type | Source: CIF §4 / GSTC';
COMMENT ON COLUMN mdg.mdg_cr_tax_number.gst_liability_date IS 'Date of liability (GSTIN only) | Source: GSTC';
COMMENT ON TABLE mdg.mdg_cr_bank IS 'SYS05 MDG – Master Data Governance (customer change requests) – Staged bank account';
COMMENT ON COLUMN mdg.mdg_cr_bank.cr_no IS 'Change request | Source: SYS';
COMMENT ON COLUMN mdg.mdg_cr_bank.account_number IS 'Account number | Source: CIF §5 / BANK';
COMMENT ON COLUMN mdg.mdg_cr_bank.account_holder IS 'Account holder name | Source: BANK';
COMMENT ON COLUMN mdg.mdg_cr_bank.bank_name IS 'Bank | Source: BANK';
COMMENT ON COLUMN mdg.mdg_cr_bank.branch IS 'Branch | Source: BANK';
COMMENT ON COLUMN mdg.mdg_cr_bank.ifsc IS 'IFSC | Source: BANK';
COMMENT ON COLUMN mdg.mdg_cr_bank.micr IS 'MICR | Source: BANK';
COMMENT ON COLUMN mdg.mdg_cr_bank.account_type IS 'Account type | Source: BANK';
COMMENT ON COLUMN mdg.mdg_cr_bank.currency IS 'Currency | Source: BANK';
COMMENT ON COLUMN mdg.mdg_cr_bank.letter_date IS 'Bank letter date | Source: BANK';
COMMENT ON COLUMN mdg.mdg_cr_bank.bank_signatory IS 'Issuing bank officer | Source: BANK';
COMMENT ON TABLE mdg.mdg_cr_contact IS 'SYS05 MDG – Master Data Governance (customer change requests) – Staged contacts';
COMMENT ON COLUMN mdg.mdg_cr_contact.cr_no IS 'Change request | Source: SYS';
COMMENT ON COLUMN mdg.mdg_cr_contact.contact_function IS 'Function | Source: CIF §6';
COMMENT ON COLUMN mdg.mdg_cr_contact.full_name IS 'Name | Source: CIF §6';
COMMENT ON COLUMN mdg.mdg_cr_contact.designation IS 'Designation | Source: CIF §6';
COMMENT ON COLUMN mdg.mdg_cr_contact.email IS 'Email | Source: CIF §6';
COMMENT ON COLUMN mdg.mdg_cr_contact.phone IS 'Phone | Source: CIF §6';
COMMENT ON TABLE mdg.mdg_cr_owner IS 'SYS05 MDG – Master Data Governance (customer change requests) – Shareholders ≥10% / beneficial owners (KYC)';
COMMENT ON COLUMN mdg.mdg_cr_owner.cr_no IS 'Change request | Source: SYS';
COMMENT ON COLUMN mdg.mdg_cr_owner.owner_name IS 'Owner | Source: CIF §7';
COMMENT ON COLUMN mdg.mdg_cr_owner.relationship IS 'Relationship | Source: CIF §7';
COMMENT ON COLUMN mdg.mdg_cr_owner.holding_pct IS 'Holding % | Source: CIF §7';
COMMENT ON TABLE mdg.mdg_validation_result IS 'SYS05 MDG – Master Data Governance (customer change requests) – Results of document and third-party validations';
COMMENT ON COLUMN mdg.mdg_validation_result.validation_id IS 'Validation ID | Source: SYS';
COMMENT ON COLUMN mdg.mdg_validation_result.cr_no IS 'Change request | Source: SYS';
COMMENT ON COLUMN mdg.mdg_validation_result.check_type IS 'CIN registry / GSTIN active & name / bank name match / sanctions / duplicate customer | Source: POL / DER';
COMMENT ON COLUMN mdg.mdg_validation_result.checked_value IS 'Value checked | Source: CIF';
COMMENT ON COLUMN mdg.mdg_validation_result.evidence_source IS 'Source of evidence | Source: REG / SANC';
COMMENT ON COLUMN mdg.mdg_validation_result.result IS 'Passed / Failed | Source: REG';
COMMENT ON COLUMN mdg.mdg_validation_result.match_score IS 'Name match score (bank check) | Source: REG';
COMMENT ON COLUMN mdg.mdg_validation_result.checked_at IS 'Checked | Source: SYS';
COMMENT ON TABLE mdg.mdg_audit_log IS 'SYS05 MDG – Master Data Governance (customer change requests) – Field-level change audit';
COMMENT ON COLUMN mdg.mdg_audit_log.audit_id IS 'Audit ID | Source: SYS';
COMMENT ON COLUMN mdg.mdg_audit_log.cr_no IS 'Change request | Source: SYS';
COMMENT ON COLUMN mdg.mdg_audit_log.object_name IS 'Object | Source: SYS';
COMMENT ON COLUMN mdg.mdg_audit_log.field_name IS 'Field | Source: SYS';
COMMENT ON COLUMN mdg.mdg_audit_log.old_value IS 'Old value | Source: SYS';
COMMENT ON COLUMN mdg.mdg_audit_log.new_value IS 'New value | Source: SYS';
COMMENT ON COLUMN mdg.mdg_audit_log.changed_by IS 'User | Source: SYS';
COMMENT ON COLUMN mdg.mdg_audit_log.changed_at IS 'Timestamp | Source: SYS';
COMMENT ON TABLE compliance.cmp_watchlist_entry IS 'SYS06 Compliance – Sanctions Screening & Third-Party Verification – Loaded sanctions / export-control list entries';
COMMENT ON COLUMN compliance.cmp_watchlist_entry.list_entry_id IS 'List entry ID | Source: SANC';
COMMENT ON COLUMN compliance.cmp_watchlist_entry.entry_name IS 'Listed name | Source: SANC';
COMMENT ON COLUMN compliance.cmp_watchlist_entry.alias IS 'Alias | Source: SANC';
COMMENT ON COLUMN compliance.cmp_watchlist_entry.country IS 'Country | Source: SANC';
COMMENT ON COLUMN compliance.cmp_watchlist_entry.party_type IS 'Entity / Individual | Source: SANC';
COMMENT ON COLUMN compliance.cmp_watchlist_entry.list_name IS 'List | Source: SANC';
COMMENT ON COLUMN compliance.cmp_watchlist_entry.date_listed IS 'Date listed | Source: SANC';
COMMENT ON COLUMN compliance.cmp_watchlist_entry.list_version_date IS 'Extract date | Source: SANC file name';
COMMENT ON TABLE compliance.cmp_screening_request IS 'SYS06 Compliance – Sanctions Screening & Third-Party Verification – Screening run per change request';
COMMENT ON COLUMN compliance.cmp_screening_request.screening_id IS 'Screening ID | Source: SYS';
COMMENT ON COLUMN compliance.cmp_screening_request.mdg_cr_no IS 'Change request | Source: SYS';
COMMENT ON COLUMN compliance.cmp_screening_request.list_version_date IS 'List version used | Source: SANC';
COMMENT ON COLUMN compliance.cmp_screening_request.screened_at IS 'Run time | Source: SYS';
COMMENT ON COLUMN compliance.cmp_screening_request.overall_result IS 'No match / Potential match | Source: DER';
COMMENT ON TABLE compliance.cmp_screened_party IS 'SYS06 Compliance – Sanctions Screening & Third-Party Verification – Each party screened and its result';
COMMENT ON COLUMN compliance.cmp_screened_party.screening_id IS 'Screening | Source: SYS';
COMMENT ON COLUMN compliance.cmp_screened_party.party_seq IS 'Sequence | Source: SYS';
COMMENT ON COLUMN compliance.cmp_screened_party.party_name IS 'Name screened | Source: CIF §1/§7/§9';
COMMENT ON COLUMN compliance.cmp_screened_party.party_type IS 'Customer / Director / Shareholder / Signatory | Source: CIF';
COMMENT ON COLUMN compliance.cmp_screened_party.country IS 'Country | Source: CIF';
COMMENT ON COLUMN compliance.cmp_screened_party.result IS 'No match / Potential match | Source: DER';
COMMENT ON COLUMN compliance.cmp_screened_party.best_match_entry_id IS 'Closest list entry if any | Source: DER';
COMMENT ON COLUMN compliance.cmp_screened_party.action IS 'Action | Source: DER';
COMMENT ON TABLE compliance.cmp_registry_verification IS 'SYS06 Compliance – Sanctions Screening & Third-Party Verification – Registry, GST and bank verification responses';
COMMENT ON COLUMN compliance.cmp_registry_verification.verification_id IS 'Verification ID | Source: SYS';
COMMENT ON COLUMN compliance.cmp_registry_verification.mdg_cr_no IS 'Change request | Source: SYS';
COMMENT ON COLUMN compliance.cmp_registry_verification.register_type IS 'Company registry / GST registry / Bank account validation | Source: REG';
COMMENT ON COLUMN compliance.cmp_registry_verification.lookup_key IS 'CIN, GSTIN or account+IFSC | Source: REG';
COMMENT ON COLUMN compliance.cmp_registry_verification.response_status IS 'Status returned | Source: REG';
COMMENT ON COLUMN compliance.cmp_registry_verification.response_name IS 'Name returned | Source: REG';
COMMENT ON COLUMN compliance.cmp_registry_verification.name_match_score IS 'Match score vs. document name | Source: REG';
COMMENT ON COLUMN compliance.cmp_registry_verification.response_json IS 'Full response payload | Source: REG';
COMMENT ON COLUMN compliance.cmp_registry_verification.verified_at IS 'Timestamp | Source: SYS';
COMMENT ON TABLE erp.erp_business_partner IS 'SYS07 ERP – Customer Master (Business Partner) – Business partner – general data';
COMMENT ON COLUMN erp.erp_business_partner.bp_number IS 'Business partner / customer number | Source: SYS';
COMMENT ON COLUMN erp.erp_business_partner.bp_category IS 'Organization / Person | Source: CFG';
COMMENT ON COLUMN erp.erp_business_partner.bp_grouping IS 'Number range group (domestic customer) | Source: CFG';
COMMENT ON COLUMN erp.erp_business_partner.legal_name IS 'Name 1–3 | Source: CIF §1';
COMMENT ON COLUMN erp.erp_business_partner.search_term IS 'Search term | Source: DER';
COMMENT ON COLUMN erp.erp_business_partner.trade_name IS 'Trade name | Source: CIF §1';
COMMENT ON COLUMN erp.erp_business_partner.constitution IS 'Legal form | Source: CIF §1';
COMMENT ON COLUMN erp.erp_business_partner.incorporation_date IS 'Date founded | Source: COI';
COMMENT ON COLUMN erp.erp_business_partner.cin IS 'Company registration number | Source: COI';
COMMENT ON COLUMN erp.erp_business_partner.industry IS 'Industry | Source: CIF §1';
COMMENT ON COLUMN erp.erp_business_partner.language IS 'Correspondence language | Source: CFG';
COMMENT ON COLUMN erp.erp_business_partner.mdg_cr_no IS 'Creating change request | Source: SYS';
COMMENT ON COLUMN erp.erp_business_partner.crm_account_id IS 'CRM account | Source: SYS';
COMMENT ON COLUMN erp.erp_business_partner.created_by IS 'Created by | Source: SYS';
COMMENT ON COLUMN erp.erp_business_partner.created_on IS 'Created on | Source: SYS';
COMMENT ON TABLE erp.erp_bp_address IS 'SYS07 ERP – Customer Master (Business Partner) – Addresses (registered office, plants)';
COMMENT ON COLUMN erp.erp_bp_address.address_id IS 'Address number | Source: SYS';
COMMENT ON COLUMN erp.erp_bp_address.bp_number IS 'Owner BP | Source: SYS';
COMMENT ON COLUMN erp.erp_bp_address.address_usage IS 'Registered / Ship-to / Bill-to / Payer | Source: CIF §2–3';
COMMENT ON COLUMN erp.erp_bp_address.street IS 'Street | Source: CIF §3';
COMMENT ON COLUMN erp.erp_bp_address.locality IS 'Locality / district | Source: CIF §3';
COMMENT ON COLUMN erp.erp_bp_address.city IS 'City | Source: CIF §3';
COMMENT ON COLUMN erp.erp_bp_address.postal_code IS 'PIN | Source: CIF §3';
COMMENT ON COLUMN erp.erp_bp_address.region_code IS 'State (GST state code) | Source: CIF §3';
COMMENT ON COLUMN erp.erp_bp_address.country IS 'Country | Source: CIF §3';
COMMENT ON COLUMN erp.erp_bp_address.phone IS 'Phone | Source: CIF §3';
COMMENT ON COLUMN erp.erp_bp_address.email IS 'Email | Source: CIF §3';
COMMENT ON TABLE erp.erp_bp_tax_number IS 'SYS07 ERP – Customer Master (Business Partner) – Tax numbers (PAN, GSTIN per state, TAN)';
COMMENT ON COLUMN erp.erp_bp_tax_number.bp_number IS 'BP | Source: SYS';
COMMENT ON COLUMN erp.erp_bp_tax_number.tax_type IS 'IN0 = PAN, IN3 = GSTIN, IN4 = TAN (illustrative codes) | Source: CIF §4';
COMMENT ON COLUMN erp.erp_bp_tax_number.tax_number IS 'Tax number | Source: CIF §4 / GSTC';
COMMENT ON COLUMN erp.erp_bp_tax_number.region_code IS 'State for GSTIN | Source: GSTC';
COMMENT ON COLUMN erp.erp_bp_tax_number.valid_from IS 'Valid from (GST liability date) | Source: GSTC';
COMMENT ON COLUMN erp.erp_bp_tax_number.verified_flag IS 'Verified against registry | Source: REG';
COMMENT ON TABLE erp.erp_bp_bank IS 'SYS07 ERP – Customer Master (Business Partner) – Bank details for payments and refunds';
COMMENT ON COLUMN erp.erp_bp_bank.bp_number IS 'BP | Source: SYS';
COMMENT ON COLUMN erp.erp_bp_bank.bank_seq IS 'Bank details ID | Source: SYS';
COMMENT ON COLUMN erp.erp_bp_bank.bank_country IS 'Bank country | Source: BANK';
COMMENT ON COLUMN erp.erp_bp_bank.bank_key_ifsc IS 'IFSC | Source: BANK';
COMMENT ON COLUMN erp.erp_bp_bank.account_number IS 'Account number | Source: BANK';
COMMENT ON COLUMN erp.erp_bp_bank.account_holder IS 'Holder | Source: BANK';
COMMENT ON COLUMN erp.erp_bp_bank.bank_name IS 'Bank | Source: BANK';
COMMENT ON COLUMN erp.erp_bp_bank.branch IS 'Branch | Source: BANK';
COMMENT ON COLUMN erp.erp_bp_bank.micr IS 'MICR | Source: BANK';
COMMENT ON COLUMN erp.erp_bp_bank.account_type IS 'Type | Source: BANK';
COMMENT ON COLUMN erp.erp_bp_bank.validated_flag IS 'Account validation passed | Source: REG';
COMMENT ON TABLE erp.erp_bp_contact IS 'SYS07 ERP – Customer Master (Business Partner) – Contact persons';
COMMENT ON COLUMN erp.erp_bp_contact.contact_person_id IS 'Contact person number | Source: SYS';
COMMENT ON COLUMN erp.erp_bp_contact.bp_number IS 'BP | Source: SYS';
COMMENT ON COLUMN erp.erp_bp_contact.contact_function IS 'Function | Source: CIF §6';
COMMENT ON COLUMN erp.erp_bp_contact.full_name IS 'Name | Source: CIF §6';
COMMENT ON COLUMN erp.erp_bp_contact.designation IS 'Designation | Source: CIF §6';
COMMENT ON COLUMN erp.erp_bp_contact.email IS 'Email | Source: CIF §6';
COMMENT ON COLUMN erp.erp_bp_contact.phone IS 'Phone | Source: CIF §6';
COMMENT ON TABLE erp.erp_customer_company_code IS 'SYS07 ERP – Customer Master (Business Partner) – Customer financial data per company code';
COMMENT ON COLUMN erp.erp_customer_company_code.bp_number IS 'Customer | Source: SYS';
COMMENT ON COLUMN erp.erp_customer_company_code.company_code IS 'Company code | Source: CSR §1';
COMMENT ON COLUMN erp.erp_customer_company_code.reconciliation_account IS 'AR reconciliation GL account | Source: CFG';
COMMENT ON COLUMN erp.erp_customer_company_code.payment_terms IS 'Payment terms | Source: CLA / SA cl.6';
COMMENT ON COLUMN erp.erp_customer_company_code.payment_method IS 'Payment method | Source: SA cl.6';
COMMENT ON COLUMN erp.erp_customer_company_code.einvoice_email IS 'e-invoice recipient | Source: CIF §8';
COMMENT ON COLUMN erp.erp_customer_company_code.tan IS 'Customer TAN (TDS) | Source: CIF §4';
COMMENT ON TABLE erp.erp_customer_sales_area IS 'SYS07 ERP – Customer Master (Business Partner) – Customer sales-area data';
COMMENT ON COLUMN erp.erp_customer_sales_area.bp_number IS 'Customer | Source: SYS';
COMMENT ON COLUMN erp.erp_customer_sales_area.sales_org IS 'Sales organisation | Source: CSR §1';
COMMENT ON COLUMN erp.erp_customer_sales_area.distribution_channel IS 'Distribution channel | Source: CSR §1';
COMMENT ON COLUMN erp.erp_customer_sales_area.division IS 'Division | Source: CSR §1';
COMMENT ON COLUMN erp.erp_customer_sales_area.currency IS 'Order currency | Source: CIF §8';
COMMENT ON COLUMN erp.erp_customer_sales_area.payment_terms IS 'Payment terms | Source: CLA / SA';
COMMENT ON COLUMN erp.erp_customer_sales_area.incoterms_code IS 'Incoterms | Source: SA cl.5';
COMMENT ON COLUMN erp.erp_customer_sales_area.incoterms_place IS 'Incoterms place | Source: SA cl.5';
COMMENT ON COLUMN erp.erp_customer_sales_area.delivering_plant IS 'Delivering plant | Source: POL Sales_Area';
COMMENT ON COLUMN erp.erp_customer_sales_area.shipping_point IS 'Shipping point | Source: POL Sales_Area';
COMMENT ON COLUMN erp.erp_customer_sales_area.tax_classification IS 'Customer liable for GST | Source: CFG';
COMMENT ON COLUMN erp.erp_customer_sales_area.order_channel IS 'EMAIL_PDF / EDI_850 | Source: CIF §8 / SA cl.4';
COMMENT ON COLUMN erp.erp_customer_sales_area.our_vendor_code_at_customer IS 'Our account at the customer | Source: CIF §8';
COMMENT ON COLUMN erp.erp_customer_sales_area.sales_rep IS 'Responsible sales rep | Source: CSR §1';
COMMENT ON TABLE erp.erp_partner_function IS 'SYS07 ERP – Customer Master (Business Partner) – Partner functions SP / SH / BP / PY';
COMMENT ON COLUMN erp.erp_partner_function.bp_number IS 'Sold-to customer | Source: SYS';
COMMENT ON COLUMN erp.erp_partner_function.sales_org IS 'Sales org | Source: CSR';
COMMENT ON COLUMN erp.erp_partner_function.distribution_channel IS 'Channel | Source: CSR';
COMMENT ON COLUMN erp.erp_partner_function.division IS 'Division | Source: CSR';
COMMENT ON COLUMN erp.erp_partner_function.partner_function IS 'SP sold-to, SH ship-to, BP bill-to, PY payer | Source: CSR §4 / CIF §3';
COMMENT ON COLUMN erp.erp_partner_function.counter IS 'Counter | Source: SYS';
COMMENT ON COLUMN erp.erp_partner_function.partner_bp_number IS 'Partner BP (separate BP if different legal address, e.g. C04 Haridwar ship-to) | Source: SYS';
COMMENT ON COLUMN erp.erp_partner_function.address_id IS 'Address used for this role | Source: SYS';
COMMENT ON COLUMN erp.erp_partner_function.gstin IS 'GSTIN for the role | Source: CIF §3';
COMMENT ON COLUMN erp.erp_partner_function.default_flag IS 'Default partner | Source: SYS';
COMMENT ON TABLE erp.erp_customer_material_info IS 'SYS07 ERP – Customer Master (Business Partner) – Customer item code → Aurevo material (from Annex A)';
COMMENT ON COLUMN erp.erp_customer_material_info.sales_org IS 'Sales org | Source: CSR';
COMMENT ON COLUMN erp.erp_customer_material_info.distribution_channel IS 'Channel | Source: CSR';
COMMENT ON COLUMN erp.erp_customer_material_info.bp_number IS 'Customer | Source: SYS';
COMMENT ON COLUMN erp.erp_customer_material_info.material IS 'Aurevo material | Source: SA Annex A';
COMMENT ON COLUMN erp.erp_customer_material_info.customer_material_no IS 'Customer item code | Source: SA Annex A';
COMMENT ON COLUMN erp.erp_customer_material_info.customer_uom IS 'Customer unit | Source: SA Annex A';
COMMENT ON COLUMN erp.erp_customer_material_info.source_contract_no IS 'Source contract | Source: SA hdr';
COMMENT ON TABLE erp.erp_uom IS 'SYS08 ERP – Product / Material Master – Units of measure';
COMMENT ON COLUMN erp.erp_uom.uom IS 'Unit code | Source: PL';
COMMENT ON COLUMN erp.erp_uom.description IS 'Description | Source: CFG';
COMMENT ON TABLE erp.erp_hsn_gst_rate IS 'SYS08 ERP – Product / Material Master – HSN code and GST rate';
COMMENT ON COLUMN erp.erp_hsn_gst_rate.hsn_code IS 'HSN | Source: PL';
COMMENT ON COLUMN erp.erp_hsn_gst_rate.description IS 'HSN description | Source: CFG';
COMMENT ON COLUMN erp.erp_hsn_gst_rate.gst_rate_pct IS 'GST rate | Source: PL';
COMMENT ON COLUMN erp.erp_hsn_gst_rate.valid_from IS 'Valid from | Source: PL';
COMMENT ON TABLE erp.erp_material IS 'SYS08 ERP – Product / Material Master – Material general data';
COMMENT ON COLUMN erp.erp_material.material IS 'Material number | Source: PL';
COMMENT ON COLUMN erp.erp_material.description IS 'Description | Source: PL';
COMMENT ON COLUMN erp.erp_material.material_type IS 'Finished product / trading goods | Source: CFG';
COMMENT ON COLUMN erp.erp_material.base_uom IS 'Base unit | Source: PL';
COMMENT ON COLUMN erp.erp_material.hsn_code IS 'HSN | Source: PL';
COMMENT ON COLUMN erp.erp_material.material_group IS 'Material group (pumps, valves, spares) | Source: DER';
COMMENT ON TABLE erp.erp_material_sales IS 'SYS08 ERP – Product / Material Master – Sales view';
COMMENT ON COLUMN erp.erp_material_sales.material IS 'Material | Source: PL';
COMMENT ON COLUMN erp.erp_material_sales.sales_org IS 'Sales org | Source: POL Sales_Area';
COMMENT ON COLUMN erp.erp_material_sales.distribution_channel IS 'Channel | Source: POL Sales_Area';
COMMENT ON COLUMN erp.erp_material_sales.sales_uom IS 'Sales unit | Source: PL';
COMMENT ON COLUMN erp.erp_material_sales.delivering_plant IS 'Supplying plant | Source: PL';
COMMENT ON COLUMN erp.erp_material_sales.tax_classification IS 'Taxable (18%) | Source: PL';
COMMENT ON COLUMN erp.erp_material_sales.item_category_group IS 'Item category group (standard) | Source: CFG';
COMMENT ON TABLE erp.erp_material_plant IS 'SYS08 ERP – Product / Material Master – Plant view (availability check)';
COMMENT ON COLUMN erp.erp_material_plant.material IS 'Material | Source: ATP';
COMMENT ON COLUMN erp.erp_material_plant.plant IS 'Plant | Source: ATP';
COMMENT ON COLUMN erp.erp_material_plant.availability_check_group IS 'ATP check group | Source: CFG';
COMMENT ON COLUMN erp.erp_material_plant.shipping_point IS 'Shipping point | Source: POL Sales_Area';
COMMENT ON COLUMN erp.erp_material_plant.picking_packing_days IS 'Included in transit time | Source: ATP Transit_Times';
COMMENT ON TABLE erp.erp_payment_terms IS 'SYS09 ERP – Pricing, Contracts & Payment Terms – Payment terms';
COMMENT ON COLUMN erp.erp_payment_terms.payment_terms_code IS 'Code | Source: POL Payment_Terms';
COMMENT ON COLUMN erp.erp_payment_terms.description IS 'Description | Source: POL Payment_Terms';
COMMENT ON COLUMN erp.erp_payment_terms.net_days IS 'Net days | Source: POL Payment_Terms';
COMMENT ON COLUMN erp.erp_payment_terms.standard_flag IS 'No approval needed (≤ 60 days) | Source: POL Payment_Terms';
COMMENT ON TABLE erp.erp_incoterms IS 'SYS09 ERP – Pricing, Contracts & Payment Terms – Incoterms';
COMMENT ON COLUMN erp.erp_incoterms.incoterms_code IS 'Code | Source: SA cl.5';
COMMENT ON COLUMN erp.erp_incoterms.version IS 'Version | Source: SA cl.5';
COMMENT ON COLUMN erp.erp_incoterms.description IS 'Description | Source: CFG';
COMMENT ON TABLE erp.erp_condition_type IS 'SYS09 ERP – Pricing, Contracts & Payment Terms – Pricing and tax condition types';
COMMENT ON COLUMN erp.erp_condition_type.condition_type IS 'PR00 list price, ZCPR customer contract price, JOIG IGST, JOCG CGST, JOSG SGST (illustrative codes) | Source: CFG';
COMMENT ON COLUMN erp.erp_condition_type.description IS 'Description | Source: CFG';
COMMENT ON COLUMN erp.erp_condition_type.calculation_type IS 'Quantity / Percentage | Source: CFG';
COMMENT ON COLUMN erp.erp_condition_type.condition_class IS 'Price / Tax / Discount | Source: CFG';
COMMENT ON TABLE erp.erp_condition_record IS 'SYS09 ERP – Pricing, Contracts & Payment Terms – Condition records (list price and contract price per customer/material)';
COMMENT ON COLUMN erp.erp_condition_record.condition_record_no IS 'Condition record number | Source: SYS';
COMMENT ON COLUMN erp.erp_condition_record.condition_type IS 'Condition type | Source: CFG';
COMMENT ON COLUMN erp.erp_condition_record.key_combination IS 'Material only (list) or Customer/Material (contract) | Source: CFG';
COMMENT ON COLUMN erp.erp_condition_record.sales_org IS 'Sales org | Source: POL';
COMMENT ON COLUMN erp.erp_condition_record.distribution_channel IS 'Channel | Source: POL';
COMMENT ON COLUMN erp.erp_condition_record.bp_number IS 'Customer (null for list price) | Source: SYS';
COMMENT ON COLUMN erp.erp_condition_record.material IS 'Material | Source: SA Annex A / PL';
COMMENT ON COLUMN erp.erp_condition_record.amount IS 'Rate (contract price or list price) | Source: SA Annex A / PL';
COMMENT ON COLUMN erp.erp_condition_record.currency IS 'Currency | Source: SA / PL';
COMMENT ON COLUMN erp.erp_condition_record.per_quantity IS 'Pricing unit | Source: SA / PL';
COMMENT ON COLUMN erp.erp_condition_record.uom IS 'Unit | Source: SA / PL';
COMMENT ON COLUMN erp.erp_condition_record.valid_from IS 'Valid from | Source: SA Annex A / PL';
COMMENT ON COLUMN erp.erp_condition_record.valid_to IS 'Valid to | Source: SA Annex A / PL';
COMMENT ON COLUMN erp.erp_condition_record.source_reference IS 'Contract number or price list FY2026-27 | Source: SA hdr / PL';
COMMENT ON TABLE erp.erp_sales_contract IS 'SYS09 ERP – Pricing, Contracts & Payment Terms – ERP outline agreement mirroring the signed supply agreement';
COMMENT ON COLUMN erp.erp_sales_contract.contract_doc_no IS 'ERP contract document number | Source: SYS';
COMMENT ON COLUMN erp.erp_sales_contract.external_contract_no IS 'Signed agreement number | Source: SA hdr';
COMMENT ON COLUMN erp.erp_sales_contract.bp_number IS 'Sold-to | Source: SYS';
COMMENT ON COLUMN erp.erp_sales_contract.sales_org IS 'Sales org | Source: POL';
COMMENT ON COLUMN erp.erp_sales_contract.distribution_channel IS 'Channel | Source: POL';
COMMENT ON COLUMN erp.erp_sales_contract.division IS 'Division | Source: POL';
COMMENT ON COLUMN erp.erp_sales_contract.valid_from IS 'Valid from | Source: SA cl.2';
COMMENT ON COLUMN erp.erp_sales_contract.valid_to IS 'Valid to | Source: SA cl.2';
COMMENT ON COLUMN erp.erp_sales_contract.payment_terms IS 'Payment terms | Source: SA cl.6';
COMMENT ON COLUMN erp.erp_sales_contract.incoterms_code IS 'Incoterms | Source: SA cl.5';
COMMENT ON COLUMN erp.erp_sales_contract.incoterms_place IS 'Place | Source: SA cl.5';
COMMENT ON COLUMN erp.erp_sales_contract.currency IS 'Currency | Source: SA';
COMMENT ON COLUMN erp.erp_sales_contract.status IS 'Status | Source: SYS';
COMMENT ON TABLE erp.erp_rebate_agreement IS 'SYS09 ERP – Pricing, Contracts & Payment Terms – Volume rebate agreements (only where the contract grants one)';
COMMENT ON COLUMN erp.erp_rebate_agreement.rebate_agreement_no IS 'Rebate agreement | Source: SYS';
COMMENT ON COLUMN erp.erp_rebate_agreement.external_contract_no IS 'Contract (C04 example – C01 has no rebate) | Source: SA cl.8';
COMMENT ON COLUMN erp.erp_rebate_agreement.bp_number IS 'Customer | Source: SYS';
COMMENT ON COLUMN erp.erp_rebate_agreement.rate_pct IS 'Rebate % | Source: SA cl.8';
COMMENT ON COLUMN erp.erp_rebate_agreement.threshold_amount IS 'Net purchases threshold (INR) | Source: SA cl.8';
COMMENT ON COLUMN erp.erp_rebate_agreement.settlement_rule IS 'Settlement | Source: SA cl.8';
COMMENT ON COLUMN erp.erp_rebate_agreement.valid_from IS 'Valid from | Source: SA cl.2';
COMMENT ON COLUMN erp.erp_rebate_agreement.valid_to IS 'Valid to | Source: SA cl.2';
COMMENT ON TABLE erp.erp_tax_determination IS 'SYS09 ERP – Pricing, Contracts & Payment Terms – GST determination by place of supply';
COMMENT ON COLUMN erp.erp_tax_determination.rule_id IS 'Rule | Source: CFG';
COMMENT ON COLUMN erp.erp_tax_determination.supply_type IS 'Intra-state (ship-to state 27) / Inter-state | Source: QT taxes';
COMMENT ON COLUMN erp.erp_tax_determination.condition_type IS 'Tax condition | Source: CFG';
COMMENT ON COLUMN erp.erp_tax_determination.rate_pct IS 'IGST 18% or CGST 9% + SGST 9% | Source: QT taxes';
COMMENT ON COLUMN erp.erp_tax_determination.seller_state_code IS 'Seller state (Maharashtra) | Source: PO vendor block';
COMMENT ON TABLE erp.cr_credit_profile IS 'SYS10 ERP – Credit Management – Credit profile per customer and segment';
COMMENT ON COLUMN erp.cr_credit_profile.bp_number IS 'Customer | Source: SYS';
COMMENT ON COLUMN erp.cr_credit_profile.credit_segment IS 'Credit control area / segment | Source: CLA';
COMMENT ON COLUMN erp.cr_credit_profile.pan IS 'PAN | Source: CLA';
COMMENT ON COLUMN erp.cr_credit_profile.risk_class IS 'Risk class | Source: CLA';
COMMENT ON COLUMN erp.cr_credit_profile.credit_limit IS 'Approved credit limit (INR) | Source: CLA';
COMMENT ON COLUMN erp.cr_credit_profile.currency IS 'Currency | Source: CLA';
COMMENT ON COLUMN erp.cr_credit_profile.approved_payment_terms IS 'Approved terms | Source: CLA';
COMMENT ON COLUMN erp.cr_credit_profile.security_required IS 'Security | Source: CLA';
COMMENT ON COLUMN erp.cr_credit_profile.next_review_date IS 'Next review | Source: CLA';
COMMENT ON COLUMN erp.cr_credit_profile.approval_ref IS 'Approval document | Source: CLA';
COMMENT ON COLUMN erp.cr_credit_profile.auto_release_rule IS 'Rule | Source: CLA / POL Credit check';
COMMENT ON TABLE erp.cr_credit_approval IS 'SYS10 ERP – Credit Management – Credit limit approval decision and basis';
COMMENT ON COLUMN erp.cr_credit_approval.approval_ref IS 'Approval number | Source: CLA';
COMMENT ON COLUMN erp.cr_credit_approval.approval_date IS 'Date | Source: CLA';
COMMENT ON COLUMN erp.cr_credit_approval.setup_request_no IS 'Set-up request | Source: CLA';
COMMENT ON COLUMN erp.cr_credit_approval.customer_name IS 'Customer | Source: CLA';
COMMENT ON COLUMN erp.cr_credit_approval.requested_limit IS 'Requested | Source: CLA';
COMMENT ON COLUMN erp.cr_credit_approval.approved_limit IS 'Approved | Source: CLA';
COMMENT ON COLUMN erp.cr_credit_approval.bureau_score IS 'External score (/100) | Source: CLA basis';
COMMENT ON COLUMN erp.cr_credit_approval.years_in_business IS 'Years | Source: CLA basis';
COMMENT ON COLUMN erp.cr_credit_approval.payment_behaviour IS 'Trade references | Source: CLA basis';
COMMENT ON COLUMN erp.cr_credit_approval.audited_turnover IS 'Latest audited turnover (INR) | Source: CLA basis';
COMMENT ON COLUMN erp.cr_credit_approval.litigation IS 'Litigation / defaults | Source: CLA basis';
COMMENT ON COLUMN erp.cr_credit_approval.approved_by IS 'Approver | Source: CLA';
COMMENT ON TABLE erp.cr_exposure_snapshot IS 'SYS10 ERP – Credit Management – Credit exposure as of a date';
COMMENT ON COLUMN erp.cr_exposure_snapshot.as_of_date IS 'Snapshot date | Source: CER';
COMMENT ON COLUMN erp.cr_exposure_snapshot.bp_number IS 'Customer | Source: SYS';
COMMENT ON COLUMN erp.cr_exposure_snapshot.open_orders IS 'Open orders | Source: CER';
COMMENT ON COLUMN erp.cr_exposure_snapshot.open_deliveries IS 'Open deliveries | Source: CER';
COMMENT ON COLUMN erp.cr_exposure_snapshot.receivables IS 'Open receivables | Source: CER';
COMMENT ON COLUMN erp.cr_exposure_snapshot.overdue_items IS 'Overdue items | Source: CER';
COMMENT ON COLUMN erp.cr_exposure_snapshot.total_exposure IS 'Total exposure | Source: CER';
COMMENT ON COLUMN erp.cr_exposure_snapshot.available_credit IS 'Limit − exposure | Source: CER';
COMMENT ON TABLE erp.cr_credit_check_log IS 'SYS10 ERP – Credit Management – Automatic credit check per sales order';
COMMENT ON COLUMN erp.cr_credit_check_log.check_id IS 'Check ID | Source: SYS';
COMMENT ON COLUMN erp.cr_credit_check_log.so_number IS 'Sales order | Source: SYS';
COMMENT ON COLUMN erp.cr_credit_check_log.bp_number IS 'Customer | Source: SYS';
COMMENT ON COLUMN erp.cr_credit_check_log.check_ts IS 'Timestamp | Source: SYS';
COMMENT ON COLUMN erp.cr_credit_check_log.order_value IS 'Order value incl. GST | Source: DER (PO total)';
COMMENT ON COLUMN erp.cr_credit_check_log.available_credit_before IS 'Available before order | Source: CER';
COMMENT ON COLUMN erp.cr_credit_check_log.overdue_flag IS 'Overdue items exist | Source: CER';
COMMENT ON COLUMN erp.cr_credit_check_log.result IS 'Passed / Blocked | Source: DER';
COMMENT ON COLUMN erp.cr_credit_check_log.release_status IS 'Released / Credit block | Source: DER';
COMMENT ON TABLE idp.idp_document IS 'SYS11 IDP – Intelligent Document Processing (document capture & extraction) – Captured document';
COMMENT ON COLUMN idp.idp_document.capture_id IS 'Capture ID | Source: SYS';
COMMENT ON COLUMN idp.idp_document.source_channel IS 'Email / upload | Source: EML';
COMMENT ON COLUMN idp.idp_document.source_message_id IS 'Originating email | Source: EML Message-ID';
COMMENT ON COLUMN idp.idp_document.file_name IS 'File | Source: EML attachment';
COMMENT ON COLUMN idp.idp_document.document_class IS 'PO / CIF / COI / GST certificate / Bank letter / Quotation / Supply agreement / Credit approval | Source: DER';
COMMENT ON COLUMN idp.idp_document.page_count IS 'Pages | Source: SYS';
COMMENT ON COLUMN idp.idp_document.captured_at IS 'Captured | Source: SYS';
COMMENT ON COLUMN idp.idp_document.overall_confidence IS 'Model confidence | Source: SYS';
COMMENT ON COLUMN idp.idp_document.status IS 'Extracted / Validated / Exported | Source: SYS';
COMMENT ON COLUMN idp.idp_document.dms_document_id IS 'Stored document | Source: SYS';
COMMENT ON TABLE idp.idp_extracted_field IS 'SYS11 IDP – Intelligent Document Processing (document capture & extraction) – Key-value fields extracted from any document class';
COMMENT ON COLUMN idp.idp_extracted_field.capture_id IS 'Capture | Source: SYS';
COMMENT ON COLUMN idp.idp_extracted_field.field_name IS 'Normalised field name | Source: DER';
COMMENT ON COLUMN idp.idp_extracted_field.occurrence IS 'Repeat index (e.g. several GSTINs) | Source: SYS';
COMMENT ON COLUMN idp.idp_extracted_field.raw_value IS 'Text as read | Source: CIF §4';
COMMENT ON COLUMN idp.idp_extracted_field.normalised_value IS 'Cleaned value | Source: DER';
COMMENT ON COLUMN idp.idp_extracted_field.page_no IS 'Page | Source: SYS';
COMMENT ON COLUMN idp.idp_extracted_field.confidence IS 'Confidence | Source: SYS';
COMMENT ON COLUMN idp.idp_extracted_field.validated_by IS 'Human validator (if any) | Source: SYS';
COMMENT ON TABLE idp.idp_po_header IS 'SYS11 IDP – Intelligent Document Processing (document capture & extraction) – Extracted purchase order header';
COMMENT ON COLUMN idp.idp_po_header.capture_id IS 'Capture | Source: SYS';
COMMENT ON COLUMN idp.idp_po_header.customer_po_no IS 'PO number | Source: PO hdr';
COMMENT ON COLUMN idp.idp_po_header.po_date IS 'PO date | Source: PO hdr';
COMMENT ON COLUMN idp.idp_po_header.buyer_name IS 'Buyer | Source: PO letterhead';
COMMENT ON COLUMN idp.idp_po_header.buyer_gstin IS 'Buyer GSTIN | Source: PO letterhead';
COMMENT ON COLUMN idp.idp_po_header.buyer_cin IS 'Buyer CIN | Source: PO letterhead';
COMMENT ON COLUMN idp.idp_po_header.vendor_code IS 'Our vendor code at customer | Source: PO hdr';
COMMENT ON COLUMN idp.idp_po_header.contract_ref IS 'Referenced agreement | Source: PO hdr';
COMMENT ON COLUMN idp.idp_po_header.currency IS 'Currency | Source: PO hdr';
COMMENT ON COLUMN idp.idp_po_header.payment_terms_text IS 'Payment terms | Source: PO hdr';
COMMENT ON COLUMN idp.idp_po_header.delivery_terms_text IS 'Delivery terms | Source: PO hdr';
COMMENT ON COLUMN idp.idp_po_header.requested_delivery_date IS 'Required delivery date | Source: PO hdr';
COMMENT ON COLUMN idp.idp_po_header.bill_to_text IS 'Bill-to block | Source: PO Bill to';
COMMENT ON COLUMN idp.idp_po_header.bill_to_gstin IS 'Bill-to GSTIN | Source: PO Bill to';
COMMENT ON COLUMN idp.idp_po_header.ship_to_text IS 'Ship-to block | Source: PO Ship to';
COMMENT ON COLUMN idp.idp_po_header.ship_to_gstin IS 'Ship-to GSTIN | Source: PO Ship to';
COMMENT ON COLUMN idp.idp_po_header.subtotal IS 'Sub-total | Source: PO totals';
COMMENT ON COLUMN idp.idp_po_header.tax_label IS 'Tax line label | Source: PO totals';
COMMENT ON COLUMN idp.idp_po_header.tax_amount IS 'Tax | Source: PO totals';
COMMENT ON COLUMN idp.idp_po_header.total_amount IS 'Total order value | Source: PO totals';
COMMENT ON COLUMN idp.idp_po_header.prepared_by IS 'Prepared by | Source: PO signatures';
COMMENT ON COLUMN idp.idp_po_header.approved_by IS 'Approved by | Source: PO signatures';
COMMENT ON TABLE idp.idp_po_line IS 'SYS11 IDP – Intelligent Document Processing (document capture & extraction) – Extracted purchase order lines';
COMMENT ON COLUMN idp.idp_po_line.capture_id IS 'Capture | Source: SYS';
COMMENT ON COLUMN idp.idp_po_line.line_no IS 'Line | Source: PO line';
COMMENT ON COLUMN idp.idp_po_line.customer_item_code IS 'Customer item code | Source: PO line';
COMMENT ON COLUMN idp.idp_po_line.vendor_part_no IS 'Vendor part (Aurevo material) | Source: PO line';
COMMENT ON COLUMN idp.idp_po_line.description IS 'Description | Source: PO line';
COMMENT ON COLUMN idp.idp_po_line.hsn_code IS 'HSN | Source: PO line';
COMMENT ON COLUMN idp.idp_po_line.quantity IS 'Quantity | Source: PO line';
COMMENT ON COLUMN idp.idp_po_line.uom IS 'Unit | Source: PO line';
COMMENT ON COLUMN idp.idp_po_line.unit_price IS 'Unit price | Source: PO line';
COMMENT ON COLUMN idp.idp_po_line.line_amount IS 'Amount | Source: PO line';
COMMENT ON TABLE integration.int_trading_partner IS 'SYS12 Integration Platform – EDI/B2B Gateway & Middleware – EDI trading partner profile (C02 Kaveri example)';
COMMENT ON COLUMN integration.int_trading_partner.partner_id IS 'Partner profile | Source: SYS';
COMMENT ON COLUMN integration.int_trading_partner.partner_name IS 'Partner | Source: EDI850 N1*BY';
COMMENT ON COLUMN integration.int_trading_partner.isa_qualifier IS 'Interchange ID qualifier | Source: EDI850 ISA05';
COMMENT ON COLUMN integration.int_trading_partner.isa_id IS 'Interchange sender ID | Source: EDI850 ISA06';
COMMENT ON COLUMN integration.int_trading_partner.gs_id IS 'Application sender code | Source: EDI850 GS02';
COMMENT ON COLUMN integration.int_trading_partner.our_isa_id IS 'Our receiver ID | Source: EDI850 ISA08';
COMMENT ON COLUMN integration.int_trading_partner.x12_version IS 'Version | Source: EDI850 GS08';
COMMENT ON COLUMN integration.int_trading_partner.transactions IS 'Transaction sets | Source: CFG';
COMMENT ON COLUMN integration.int_trading_partner.erp_bp_number IS 'Customer | Source: SYS';
COMMENT ON TABLE integration.int_partner_location_xref IS 'SYS12 Integration Platform – EDI/B2B Gateway & Middleware – EDI N1 location codes → ERP partners';
COMMENT ON COLUMN integration.int_partner_location_xref.partner_id IS 'Partner | Source: SYS';
COMMENT ON COLUMN integration.int_partner_location_xref.n1_qualifier IS 'BY / ST / BT | Source: EDI850 N1';
COMMENT ON COLUMN integration.int_partner_location_xref.location_code IS 'Buyer-assigned code | Source: EDI850 N1*92';
COMMENT ON COLUMN integration.int_partner_location_xref.erp_partner_function IS 'SP / SH / BP | Source: DER';
COMMENT ON COLUMN integration.int_partner_location_xref.erp_bp_number IS 'ERP partner | Source: SYS';
COMMENT ON TABLE integration.int_edi_interchange IS 'SYS12 Integration Platform – EDI/B2B Gateway & Middleware – EDI interchanges in and out';
COMMENT ON COLUMN integration.int_edi_interchange.interchange_id IS 'Interchange record | Source: SYS';
COMMENT ON COLUMN integration.int_edi_interchange.partner_id IS 'Partner | Source: SYS';
COMMENT ON COLUMN integration.int_edi_interchange.direction IS 'Inbound / Outbound | Source: SYS';
COMMENT ON COLUMN integration.int_edi_interchange.isa_control_no IS 'Interchange control number | Source: EDI850 ISA13';
COMMENT ON COLUMN integration.int_edi_interchange.gs_control_no IS 'Group control number | Source: EDI850 GS06';
COMMENT ON COLUMN integration.int_edi_interchange.interchange_ts IS 'Date/time | Source: EDI850 ISA09-10';
COMMENT ON COLUMN integration.int_edi_interchange.test_indicator IS 'P = production | Source: EDI850 ISA15';
COMMENT ON COLUMN integration.int_edi_interchange.raw_file IS 'Raw payload reference | Source: EDI850';
COMMENT ON COLUMN integration.int_edi_interchange.status IS 'Received / Translated / Processed / Error | Source: SYS';
COMMENT ON TABLE integration.int_edi_850_header IS 'SYS12 Integration Platform – EDI/B2B Gateway & Middleware – Translated 850 purchase order header';
COMMENT ON COLUMN integration.int_edi_850_header.transaction_id IS 'Transaction record | Source: SYS';
COMMENT ON COLUMN integration.int_edi_850_header.interchange_id IS 'Interchange | Source: SYS';
COMMENT ON COLUMN integration.int_edi_850_header.st_control_no IS 'Transaction set control | Source: EDI850 ST02';
COMMENT ON COLUMN integration.int_edi_850_header.purpose_code IS '00 = original | Source: EDI850 BEG01';
COMMENT ON COLUMN integration.int_edi_850_header.po_type IS 'SA = stand-alone order | Source: EDI850 BEG02';
COMMENT ON COLUMN integration.int_edi_850_header.po_number IS 'Customer PO number | Source: EDI850 BEG03';
COMMENT ON COLUMN integration.int_edi_850_header.po_date IS 'PO date | Source: EDI850 BEG05';
COMMENT ON COLUMN integration.int_edi_850_header.currency IS 'Currency | Source: EDI850 CUR02';
COMMENT ON COLUMN integration.int_edi_850_header.contract_ref IS 'Contract number | Source: EDI850 REF*CT';
COMMENT ON COLUMN integration.int_edi_850_header.vendor_ref IS 'Our vendor number at customer | Source: EDI850 REF*VR';
COMMENT ON COLUMN integration.int_edi_850_header.terms_net_days IS 'Net days | Source: EDI850 ITD07';
COMMENT ON COLUMN integration.int_edi_850_header.requested_delivery_date IS 'Delivery requested | Source: EDI850 DTM*002';
COMMENT ON COLUMN integration.int_edi_850_header.buyer_code IS 'Buyer location | Source: EDI850 N1*BY';
COMMENT ON COLUMN integration.int_edi_850_header.ship_to_code IS 'Ship-to location | Source: EDI850 N1*ST';
COMMENT ON COLUMN integration.int_edi_850_header.bill_to_code IS 'Bill-to location | Source: EDI850 N1*BT';
COMMENT ON TABLE integration.int_edi_850_line IS 'SYS12 Integration Platform – EDI/B2B Gateway & Middleware – Translated 850 PO1 lines';
COMMENT ON COLUMN integration.int_edi_850_line.transaction_id IS 'Transaction | Source: SYS';
COMMENT ON COLUMN integration.int_edi_850_line.line_no IS 'Line | Source: EDI850 PO101';
COMMENT ON COLUMN integration.int_edi_850_line.quantity IS 'Quantity | Source: EDI850 PO102';
COMMENT ON COLUMN integration.int_edi_850_line.uom IS 'Unit | Source: EDI850 PO103';
COMMENT ON COLUMN integration.int_edi_850_line.unit_price IS 'Unit price | Source: EDI850 PO104';
COMMENT ON COLUMN integration.int_edi_850_line.buyer_part_no IS 'Customer item code | Source: EDI850 PO1 BP';
COMMENT ON COLUMN integration.int_edi_850_line.vendor_part_no IS 'Aurevo material | Source: EDI850 PO1 VP';
COMMENT ON TABLE integration.int_message_log IS 'SYS12 Integration Platform – EDI/B2B Gateway & Middleware – System-to-system message monitoring';
COMMENT ON COLUMN integration.int_message_log.message_id IS 'Message ID | Source: SYS';
COMMENT ON COLUMN integration.int_message_log.interface_name IS 'Interface (MDG→ERP BP, ERP→CRM account, EDI 850→OMS, ERP→EDI 855 …) | Source: CFG';
COMMENT ON COLUMN integration.int_message_log.source_system IS 'Sender | Source: CFG';
COMMENT ON COLUMN integration.int_message_log.target_system IS 'Receiver | Source: CFG';
COMMENT ON COLUMN integration.int_message_log.business_key IS 'Business key | Source: SYS';
COMMENT ON COLUMN integration.int_message_log.sent_at IS 'Sent | Source: SYS';
COMMENT ON COLUMN integration.int_message_log.status IS 'Success / Error / Retry | Source: SYS';
COMMENT ON TABLE integration.int_key_mapping IS 'SYS12 Integration Platform – EDI/B2B Gateway & Middleware – Cross-system identifier map';
COMMENT ON COLUMN integration.int_key_mapping.object_type IS 'Customer / Contract / Order / Material | Source: CFG';
COMMENT ON COLUMN integration.int_key_mapping.canonical_key IS 'Canonical key | Source: SYS';
COMMENT ON COLUMN integration.int_key_mapping.system_code IS 'CRM / MDG / ERP / CREDIT / EDI / OMS / CUSTOMER | Source: CFG';
COMMENT ON COLUMN integration.int_key_mapping.system_key IS 'Identifier in that system (e.g. CRM ACC-000101, customer''s vendor code V-20456) | Source: SYS';
COMMENT ON COLUMN integration.int_key_mapping.valid_from IS 'Mapping valid from | Source: SYS';
COMMENT ON TABLE oms.oms_policy_rule IS 'SYS13 OMS – Order Management / Order Desk Orchestration – Order desk policies';
COMMENT ON COLUMN oms.oms_policy_rule.rule_code IS 'Rule code | Source: POL Policies';
COMMENT ON COLUMN oms.oms_policy_rule.policy_name IS 'Policy | Source: POL Policies';
COMMENT ON COLUMN oms.oms_policy_rule.rule_text IS 'Rule | Source: POL Policies';
COMMENT ON COLUMN oms.oms_policy_rule.parameter_value IS 'Numeric parameter (e.g. tolerance %, SLA hours) | Source: POL Policies';
COMMENT ON TABLE oms.oms_order_intake IS 'SYS13 OMS – Order Management / Order Desk Orchestration – One record per received customer PO';
COMMENT ON COLUMN oms.oms_order_intake.intake_id IS 'Intake ID | Source: SYS';
COMMENT ON COLUMN oms.oms_order_intake.channel IS 'EMAIL_PDF / EDI_850 | Source: EML-PO / EDI850';
COMMENT ON COLUMN oms.oms_order_intake.source_reference IS 'Email Message-ID or EDI interchange | Source: EML Message-ID / ISA13';
COMMENT ON COLUMN oms.oms_order_intake.idp_capture_id IS 'Extraction (email channel) | Source: SYS';
COMMENT ON COLUMN oms.oms_order_intake.edi_transaction_id IS 'Translated 850 (EDI channel) | Source: SYS';
COMMENT ON COLUMN oms.oms_order_intake.case_id IS 'Service case | Source: SYS';
COMMENT ON COLUMN oms.oms_order_intake.sold_to_bp IS 'Sold-to determined from PO | Source: DER (PO buyer GSTIN/vendor code)';
COMMENT ON COLUMN oms.oms_order_intake.customer_po_no IS 'PO number (sold-to + PO no. unique = duplicate check) | Source: PO hdr / BEG03';
COMMENT ON COLUMN oms.oms_order_intake.po_date IS 'PO date | Source: PO hdr';
COMMENT ON COLUMN oms.oms_order_intake.received_at IS 'Received | Source: EML Date / ISA';
COMMENT ON COLUMN oms.oms_order_intake.contract_ref IS 'Agreement quoted on PO | Source: PO hdr';
COMMENT ON COLUMN oms.oms_order_intake.ship_to_bp IS 'Ship-to determined | Source: DER (PO ship-to)';
COMMENT ON COLUMN oms.oms_order_intake.requested_delivery_date IS 'Requested date | Source: PO hdr';
COMMENT ON COLUMN oms.oms_order_intake.po_total_incl_tax IS 'PO total | Source: PO totals';
COMMENT ON COLUMN oms.oms_order_intake.ack_due_at IS 'Acknowledge by | Source: POL SLA';
COMMENT ON COLUMN oms.oms_order_intake.erp_so_number IS 'Created sales order | Source: SYS';
COMMENT ON COLUMN oms.oms_order_intake.status IS 'Received / Validated / Order created / Acknowledged and released | Source: SYS';
COMMENT ON TABLE oms.oms_order_intake_line IS 'SYS13 OMS – Order Management / Order Desk Orchestration – PO lines with mapping and price comparison';
COMMENT ON COLUMN oms.oms_order_intake_line.intake_id IS 'Intake | Source: SYS';
COMMENT ON COLUMN oms.oms_order_intake_line.line_no IS 'PO line | Source: PO line';
COMMENT ON COLUMN oms.oms_order_intake_line.customer_item_code IS 'Customer item | Source: PO line';
COMMENT ON COLUMN oms.oms_order_intake_line.mapped_material IS 'Material from customer-material info | Source: DER (customer-material info)';
COMMENT ON COLUMN oms.oms_order_intake_line.quantity IS 'Quantity | Source: PO line';
COMMENT ON COLUMN oms.oms_order_intake_line.uom IS 'Unit | Source: PO line';
COMMENT ON COLUMN oms.oms_order_intake_line.po_unit_price IS 'PO price | Source: PO line';
COMMENT ON COLUMN oms.oms_order_intake_line.contract_price IS 'Contract price | Source: SA Annex A (via condition record)';
COMMENT ON COLUMN oms.oms_order_intake_line.price_variance_pct IS '(PO − contract) / contract × 100 | Source: DER';
COMMENT ON TABLE oms.oms_validation_check IS 'SYS13 OMS – Order Management / Order Desk Orchestration – Validation results per intake';
COMMENT ON COLUMN oms.oms_validation_check.check_id IS 'Check ID | Source: SYS';
COMMENT ON COLUMN oms.oms_validation_check.intake_id IS 'Intake | Source: SYS';
COMMENT ON COLUMN oms.oms_validation_check.rule_code IS 'Rule | Source: POL';
COMMENT ON COLUMN oms.oms_validation_check.result IS 'Passed / Failed | Source: DER';
COMMENT ON COLUMN oms.oms_validation_check.detail IS 'Detail | Source: DER';
COMMENT ON COLUMN oms.oms_validation_check.checked_at IS 'Timestamp | Source: SYS';
COMMENT ON TABLE oms.oms_order_status_event IS 'SYS13 OMS – Order Management / Order Desk Orchestration – Order status timeline';
COMMENT ON COLUMN oms.oms_order_status_event.event_id IS 'Event | Source: SYS';
COMMENT ON COLUMN oms.oms_order_status_event.intake_id IS 'Intake | Source: SYS';
COMMENT ON COLUMN oms.oms_order_status_event.status IS 'Status reached | Source: SYS';
COMMENT ON COLUMN oms.oms_order_status_event.event_ts IS 'Timestamp | Source: SYS';
COMMENT ON COLUMN oms.oms_order_status_event.actor IS 'Who / what | Source: SYS';
COMMENT ON TABLE oms.oms_acknowledgement IS 'SYS13 OMS – Order Management / Order Desk Orchestration – Order acknowledgement sent to the customer';
COMMENT ON COLUMN oms.oms_acknowledgement.ack_id IS 'Acknowledgement | Source: SYS';
COMMENT ON COLUMN oms.oms_acknowledgement.intake_id IS 'Intake | Source: SYS';
COMMENT ON COLUMN oms.oms_acknowledgement.ack_channel IS 'Email + PDF or EDI 855 | Source: POL SLA';
COMMENT ON COLUMN oms.oms_acknowledgement.recipient IS 'Recipient / EDI partner | Source: PO / CIF §6';
COMMENT ON COLUMN oms.oms_acknowledgement.confirmed_delivery_date IS 'Promised date | Source: DER (ATP)';
COMMENT ON COLUMN oms.oms_acknowledgement.sent_at IS 'Sent | Source: SYS';
COMMENT ON COLUMN oms.oms_acknowledgement.sla_met IS 'sent_at ≤ ack_due_at | Source: DER';
COMMENT ON TABLE erp.sd_sales_order IS 'SYS14 ERP – Sales & Distribution (Sales Orders) – Sales order header';
COMMENT ON COLUMN erp.sd_sales_order.so_number IS 'Sales order number | Source: SYS';
COMMENT ON COLUMN erp.sd_sales_order.order_type IS 'Standard order | Source: POL';
COMMENT ON COLUMN erp.sd_sales_order.sales_org IS 'Sales org | Source: POL Sales_Area';
COMMENT ON COLUMN erp.sd_sales_order.distribution_channel IS 'Channel | Source: POL Sales_Area';
COMMENT ON COLUMN erp.sd_sales_order.division IS 'Division | Source: POL Sales_Area';
COMMENT ON COLUMN erp.sd_sales_order.sold_to_bp IS 'Sold-to | Source: DER';
COMMENT ON COLUMN erp.sd_sales_order.customer_po_no IS 'Customer reference | Source: PO hdr';
COMMENT ON COLUMN erp.sd_sales_order.customer_po_date IS 'Customer reference date | Source: PO hdr';
COMMENT ON COLUMN erp.sd_sales_order.po_channel IS 'PO type / channel | Source: EML-PO / EDI850';
COMMENT ON COLUMN erp.sd_sales_order.contract_doc_no IS 'Reference ERP contract | Source: DER';
COMMENT ON COLUMN erp.sd_sales_order.requested_delivery_date IS 'Requested date | Source: PO hdr';
COMMENT ON COLUMN erp.sd_sales_order.payment_terms IS 'Payment terms | Source: SA / master data';
COMMENT ON COLUMN erp.sd_sales_order.incoterms_code IS 'Incoterms | Source: SA / master data';
COMMENT ON COLUMN erp.sd_sales_order.incoterms_place IS 'Place | Source: SA / master data';
COMMENT ON COLUMN erp.sd_sales_order.currency IS 'Currency | Source: PO';
COMMENT ON COLUMN erp.sd_sales_order.net_value IS 'Net value | Source: DER (= PO sub-total)';
COMMENT ON COLUMN erp.sd_sales_order.tax_value IS 'GST | Source: DER';
COMMENT ON COLUMN erp.sd_sales_order.gross_value IS 'Gross value | Source: DER (= PO total)';
COMMENT ON COLUMN erp.sd_sales_order.credit_status IS 'Credit status | Source: DER (credit check)';
COMMENT ON COLUMN erp.sd_sales_order.overall_status IS 'Status | Source: SYS';
COMMENT ON COLUMN erp.sd_sales_order.created_by IS 'Creator | Source: SYS';
COMMENT ON COLUMN erp.sd_sales_order.created_at IS 'Created | Source: SYS';
COMMENT ON TABLE erp.sd_order_partner IS 'SYS14 ERP – Sales & Distribution (Sales Orders) – Partners on the order';
COMMENT ON COLUMN erp.sd_order_partner.so_number IS 'Sales order | Source: SYS';
COMMENT ON COLUMN erp.sd_order_partner.partner_function IS 'SP / SH / BP / PY | Source: master data';
COMMENT ON COLUMN erp.sd_order_partner.bp_number IS 'Partner | Source: master data';
COMMENT ON COLUMN erp.sd_order_partner.address_text IS 'Address on order | Source: PO Ship to';
COMMENT ON COLUMN erp.sd_order_partner.gstin IS 'GSTIN | Source: PO Ship to';
COMMENT ON COLUMN erp.sd_order_partner.state_code IS 'State (drives place of supply) | Source: PO Ship to';
COMMENT ON TABLE erp.sd_order_item IS 'SYS14 ERP – Sales & Distribution (Sales Orders) – Order items';
COMMENT ON COLUMN erp.sd_order_item.so_number IS 'Sales order | Source: SYS';
COMMENT ON COLUMN erp.sd_order_item.item_no IS 'Item (= PO line) | Source: PO line';
COMMENT ON COLUMN erp.sd_order_item.material IS 'Material | Source: DER (info record)';
COMMENT ON COLUMN erp.sd_order_item.customer_material_no IS 'Customer item | Source: PO line';
COMMENT ON COLUMN erp.sd_order_item.description IS 'Description | Source: master data';
COMMENT ON COLUMN erp.sd_order_item.hsn_code IS 'HSN | Source: master data';
COMMENT ON COLUMN erp.sd_order_item.order_qty IS 'Quantity | Source: PO line';
COMMENT ON COLUMN erp.sd_order_item.uom IS 'Unit | Source: PO line';
COMMENT ON COLUMN erp.sd_order_item.plant IS 'Delivering plant | Source: master data';
COMMENT ON COLUMN erp.sd_order_item.shipping_point IS 'Shipping point | Source: master data';
COMMENT ON COLUMN erp.sd_order_item.item_category IS 'Standard item | Source: CFG';
COMMENT ON COLUMN erp.sd_order_item.net_price IS 'Determined price | Source: condition record';
COMMENT ON COLUMN erp.sd_order_item.net_value IS 'Qty × price | Source: DER';
COMMENT ON COLUMN erp.sd_order_item.tax_amount IS 'GST on item | Source: DER';
COMMENT ON COLUMN erp.sd_order_item.gross_value IS 'Item gross | Source: DER';
COMMENT ON TABLE erp.sd_schedule_line IS 'SYS14 ERP – Sales & Distribution (Sales Orders) – Requested vs confirmed quantities and dates';
COMMENT ON COLUMN erp.sd_schedule_line.so_number IS 'Sales order | Source: SYS';
COMMENT ON COLUMN erp.sd_schedule_line.item_no IS 'Item | Source: SYS';
COMMENT ON COLUMN erp.sd_schedule_line.schedule_line_no IS 'Schedule line | Source: SYS';
COMMENT ON COLUMN erp.sd_schedule_line.requested_date IS 'Requested | Source: PO hdr';
COMMENT ON COLUMN erp.sd_schedule_line.requested_qty IS 'Requested qty | Source: PO line';
COMMENT ON COLUMN erp.sd_schedule_line.confirmed_date IS 'Confirmed delivery date | Source: DER (ATP)';
COMMENT ON COLUMN erp.sd_schedule_line.confirmed_qty IS 'Confirmed qty | Source: DER (ATP)';
COMMENT ON COLUMN erp.sd_schedule_line.planned_goods_issue_date IS 'Goods issue = delivery − transit days | Source: DER (ATP + transit)';
COMMENT ON TABLE erp.sd_pricing_element IS 'SYS14 ERP – Sales & Distribution (Sales Orders) – Price and tax conditions per item';
COMMENT ON COLUMN erp.sd_pricing_element.so_number IS 'Sales order | Source: SYS';
COMMENT ON COLUMN erp.sd_pricing_element.item_no IS 'Item | Source: SYS';
COMMENT ON COLUMN erp.sd_pricing_element.step_no IS 'Pricing procedure step | Source: CFG';
COMMENT ON COLUMN erp.sd_pricing_element.condition_type IS 'Condition | Source: CFG';
COMMENT ON COLUMN erp.sd_pricing_element.condition_rate IS 'Rate (amount or %) | Source: condition record / tax rule';
COMMENT ON COLUMN erp.sd_pricing_element.condition_base IS 'Base value | Source: DER';
COMMENT ON COLUMN erp.sd_pricing_element.condition_value IS 'Value | Source: DER';
COMMENT ON COLUMN erp.sd_pricing_element.condition_record_no IS 'Source record | Source: SYS';
COMMENT ON TABLE erp.sd_incompletion_log IS 'SYS14 ERP – Sales & Distribution (Sales Orders) – Missing-data log (empty in the happy flow)';
COMMENT ON COLUMN erp.sd_incompletion_log.so_number IS 'Sales order | Source: SYS';
COMMENT ON COLUMN erp.sd_incompletion_log.item_no IS '0 = header | Source: SYS';
COMMENT ON COLUMN erp.sd_incompletion_log.field_name IS 'Missing field | Source: POL Completeness';
COMMENT ON COLUMN erp.sd_incompletion_log.status IS 'Open / Resolved | Source: SYS';
COMMENT ON TABLE erp.sd_document_flow IS 'SYS14 ERP – Sales & Distribution (Sales Orders) – Links between preceding and subsequent documents';
COMMENT ON COLUMN erp.sd_document_flow.preceding_doc IS 'Contract or quotation | Source: SYS';
COMMENT ON COLUMN erp.sd_document_flow.preceding_type IS 'Type | Source: SYS';
COMMENT ON COLUMN erp.sd_document_flow.subsequent_doc IS 'Sales order | Source: SYS';
COMMENT ON COLUMN erp.sd_document_flow.subsequent_type IS 'Type | Source: SYS';
COMMENT ON TABLE erp.sd_output IS 'SYS14 ERP – Sales & Distribution (Sales Orders) – Order confirmation outputs';
COMMENT ON COLUMN erp.sd_output.output_id IS 'Output | Source: SYS';
COMMENT ON COLUMN erp.sd_output.so_number IS 'Sales order | Source: SYS';
COMMENT ON COLUMN erp.sd_output.output_type IS 'Order confirmation (email PDF) / EDI 855 | Source: POL SLA';
COMMENT ON COLUMN erp.sd_output.medium IS 'EMAIL / EDI | Source: POL SLA';
COMMENT ON COLUMN erp.sd_output.recipient IS 'Recipient | Source: CIF §6 / PO';
COMMENT ON COLUMN erp.sd_output.sent_at IS 'Sent | Source: SYS';
COMMENT ON COLUMN erp.sd_output.status IS 'Pending / Sent | Source: SYS';
COMMENT ON TABLE erp.atp_stock_snapshot IS 'SYS15 Supply Planning – Inventory & Available-to-Promise – ATP by plant and material';
COMMENT ON COLUMN erp.atp_stock_snapshot.snapshot_ts IS 'Snapshot (IST) | Source: ATP';
COMMENT ON COLUMN erp.atp_stock_snapshot.plant IS 'Plant | Source: ATP';
COMMENT ON COLUMN erp.atp_stock_snapshot.material IS 'Material | Source: ATP';
COMMENT ON COLUMN erp.atp_stock_snapshot.unrestricted_stock IS 'Unrestricted stock | Source: ATP';
COMMENT ON COLUMN erp.atp_stock_snapshot.reserved_qty IS 'Reserved for existing orders | Source: ATP';
COMMENT ON COLUMN erp.atp_stock_snapshot.atp_qty IS 'Available to promise | Source: ATP';
COMMENT ON COLUMN erp.atp_stock_snapshot.uom IS 'Unit | Source: ATP';
COMMENT ON COLUMN erp.atp_stock_snapshot.planned_receipts IS 'Planned receipts until 31-Dec-2026 | Source: ATP';
COMMENT ON TABLE erp.atp_transit_time IS 'SYS15 Supply Planning – Inventory & Available-to-Promise – Transit days by destination state';
COMMENT ON COLUMN erp.atp_transit_time.destination_state_code IS 'State code | Source: ATP Transit_Times';
COMMENT ON COLUMN erp.atp_transit_time.destination_state IS 'State | Source: ATP Transit_Times';
COMMENT ON COLUMN erp.atp_transit_time.transit_days IS 'Calendar days incl. 1 day picking & packing | Source: ATP Transit_Times';
COMMENT ON COLUMN erp.atp_transit_time.mode IS 'Mode | Source: ATP Transit_Times';
COMMENT ON TABLE erp.atp_check_result IS 'SYS15 Supply Planning – Inventory & Available-to-Promise – Availability check per order item';
COMMENT ON COLUMN erp.atp_check_result.check_id IS 'Check | Source: SYS';
COMMENT ON COLUMN erp.atp_check_result.so_number IS 'Sales order | Source: SYS';
COMMENT ON COLUMN erp.atp_check_result.item_no IS 'Item | Source: SYS';
COMMENT ON COLUMN erp.atp_check_result.plant IS 'Plant | Source: ATP';
COMMENT ON COLUMN erp.atp_check_result.material IS 'Material | Source: PO / info record';
COMMENT ON COLUMN erp.atp_check_result.requested_qty IS 'Requested | Source: PO line';
COMMENT ON COLUMN erp.atp_check_result.requested_date IS 'Requested date | Source: PO hdr';
COMMENT ON COLUMN erp.atp_check_result.atp_before IS 'ATP before this order | Source: ATP';
COMMENT ON COLUMN erp.atp_check_result.confirmed_qty IS 'Confirmed | Source: DER';
COMMENT ON COLUMN erp.atp_check_result.planned_goods_issue_date IS 'Goods issue | Source: DER';
COMMENT ON COLUMN erp.atp_check_result.promise_date IS 'Goods issue + transit days | Source: DER';
COMMENT ON COLUMN erp.atp_check_result.result IS 'Full / Partial / None | Source: DER';
COMMENT ON TABLE erp.atp_requirement IS 'SYS15 Supply Planning – Inventory & Available-to-Promise – Sales order requirement (reduces ATP)';
COMMENT ON COLUMN erp.atp_requirement.requirement_id IS 'Requirement | Source: SYS';
COMMENT ON COLUMN erp.atp_requirement.so_number IS 'Sales order | Source: SYS';
COMMENT ON COLUMN erp.atp_requirement.item_no IS 'Item | Source: SYS';
COMMENT ON COLUMN erp.atp_requirement.plant IS 'Plant | Source: ATP';
COMMENT ON COLUMN erp.atp_requirement.material IS 'Material | Source: DER';
COMMENT ON COLUMN erp.atp_requirement.quantity IS 'Quantity | Source: PO line';
COMMENT ON COLUMN erp.atp_requirement.requirement_date IS 'Material availability / goods issue date | Source: DER';
COMMENT ON COLUMN erp.atp_requirement.status IS 'Open / Delivered | Source: SYS';
COMMENT ON TABLE dms.dms_document_type IS 'SYS16 DMS – Document Management / Content Repository – Document types and retention';
COMMENT ON COLUMN dms.dms_document_type.type_code IS 'Type code (CSR, CIF, COI, GSTC, BANK, QT, SA, CLA, PO, EDI, OC) | Source: CFG';
COMMENT ON COLUMN dms.dms_document_type.description IS 'Description | Source: CFG';
COMMENT ON COLUMN dms.dms_document_type.package_folder IS 'Folder in the input package | Source: Input package';
COMMENT ON COLUMN dms.dms_document_type.retention_years IS 'Retention period (illustrative, set by policy) | Source: CFG';
COMMENT ON TABLE dms.dms_document IS 'SYS16 DMS – Document Management / Content Repository – Stored document';
COMMENT ON COLUMN dms.dms_document.document_id IS 'Document ID | Source: SYS';
COMMENT ON COLUMN dms.dms_document.type_code IS 'Type | Source: DER';
COMMENT ON COLUMN dms.dms_document.file_name IS 'File | Source: file';
COMMENT ON COLUMN dms.dms_document.mime_type IS 'MIME | Source: file';
COMMENT ON COLUMN dms.dms_document.sha256 IS 'Content hash | Source: SYS';
COMMENT ON COLUMN dms.dms_document.storage_uri IS 'Location | Source: SYS';
COMMENT ON COLUMN dms.dms_document.sender IS 'Received from | Source: EML From';
COMMENT ON COLUMN dms.dms_document.received_at IS 'Received | Source: EML Date';
COMMENT ON COLUMN dms.dms_document.document_date IS 'Date printed on the document | Source: document';
COMMENT ON COLUMN dms.dms_document.document_reference IS 'Main reference on the document | Source: document';
COMMENT ON COLUMN dms.dms_document.customer_name IS 'Customer | Source: document';
COMMENT ON COLUMN dms.dms_document.version IS 'Version | Source: SYS';
COMMENT ON TABLE dms.dms_document_link IS 'SYS16 DMS – Document Management / Content Repository – Link from document to business objects in other systems';
COMMENT ON COLUMN dms.dms_document_link.document_id IS 'Document | Source: SYS';
COMMENT ON COLUMN dms.dms_document_link.system_code IS 'CRM / MDG / ERP CM / CLM / CREDIT / OMS / ERP SD | Source: SYS';
COMMENT ON COLUMN dms.dms_document_link.object_type IS 'Business object type | Source: SYS';
COMMENT ON COLUMN dms.dms_document_link.object_key IS 'Object key | Source: SYS';
COMMENT ON COLUMN dms.dms_document_link.linked_at IS 'Linked | Source: SYS';

-- ========================= 5. COMMIT AND VERIFY ===========================
COMMIT;

SELECT table_schema, COUNT(*) AS tables
FROM information_schema.tables
WHERE table_schema IN ('crm', 'service_desk', 'cpq', 'clm', 'mdg', 'compliance', 'erp', 'idp', 'integration', 'oms', 'dms')
GROUP BY table_schema ORDER BY table_schema;
-- Expected total: 92 tables

-- ================ 6. CROSS-APPLICATION REFERENCES (NOT ENFORCED) ================
-- child_schema.table.column  ->  parent_schema.table.column
--   crm.crm_account.erp_bp_number  ->  erp.erp_business_partner.bp_number
--   crm.crm_opportunity.quotation_no  ->  cpq.cpq_quote.quote_no
--   crm.crm_opportunity.contract_no  ->  clm.clm_contract.contract_no
--   crm.crm_customer_setup_request.mdg_cr_no  ->  mdg.mdg_change_request.cr_no
--   crm.crm_setup_request_document.dms_document_id  ->  dms.dms_document.document_id
--   service_desk.csd_message_attachment.dms_document_id  ->  dms.dms_document.document_id
--   service_desk.csd_case.crm_account_id  ->  crm.crm_account.account_id
--   service_desk.csd_outbound_message.erp_so_number  ->  erp.sd_sales_order.so_number
--   cpq.cpq_quote.opportunity_id  ->  crm.crm_opportunity.opportunity_id
--   cpq.cpq_quote_line.material  ->  erp.erp_material.material
--   clm.clm_contract.quotation_ref  ->  cpq.cpq_quote.quote_no
--   clm.clm_price_annex_line.material  ->  erp.erp_material.material
--   mdg.mdg_change_request.source_request_no  ->  crm.crm_customer_setup_request.request_no
--   mdg.mdg_change_request.erp_bp_number  ->  erp.erp_business_partner.bp_number
--   compliance.cmp_screening_request.mdg_cr_no  ->  mdg.mdg_change_request.cr_no
--   compliance.cmp_registry_verification.mdg_cr_no  ->  mdg.mdg_change_request.cr_no
--   erp.erp_business_partner.mdg_cr_no  ->  mdg.mdg_change_request.cr_no
--   erp.erp_business_partner.crm_account_id  ->  crm.crm_account.account_id
--   erp.erp_sales_contract.external_contract_no  ->  clm.clm_contract.contract_no
--   erp.cr_credit_approval.setup_request_no  ->  crm.crm_customer_setup_request.request_no
--   idp.idp_document.source_message_id  ->  service_desk.csd_inbound_message.message_id
--   idp.idp_document.dms_document_id  ->  dms.dms_document.document_id
--   integration.int_trading_partner.erp_bp_number  ->  erp.erp_business_partner.bp_number
--   integration.int_partner_location_xref.erp_bp_number  ->  erp.erp_business_partner.bp_number
--   oms.oms_order_intake.idp_capture_id  ->  idp.idp_po_header.capture_id
--   oms.oms_order_intake.edi_transaction_id  ->  integration.int_edi_850_header.transaction_id
--   oms.oms_order_intake.case_id  ->  service_desk.csd_case.case_id
--   oms.oms_order_intake.sold_to_bp  ->  erp.erp_business_partner.bp_number
--   oms.oms_order_intake.ship_to_bp  ->  erp.erp_business_partner.bp_number
--   oms.oms_order_intake.erp_so_number  ->  erp.sd_sales_order.so_number
--   oms.oms_order_intake_line.mapped_material  ->  erp.erp_material.material
